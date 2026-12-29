-- Isolated replay only. No real contacts, outbound network or dispatch state.
begin;
do $$
begin
  if current_setting('aqaba.isolated_ci',true) is distinct from 'yes'
     or inet_client_addr() is not null or to_regclass('public.publication_jobs') is null then
    raise exception 'Requires isolated replay' using errcode='42501';
  end if;
end $$;

-- One opaque address per authenticated subject. No phone numbers or message bodies.
create table private.notice_destinations (
  id uuid primary key default gen_random_uuid(),
  subject uuid not null unique references auth.users(id) on delete restrict
);
create table private.notice_permissions (
  id uuid primary key default gen_random_uuid(),
  destination_id uuid not null references private.notice_destinations,
  scope text not null check(scope='whatsapp_listing_alerts'),
  proof_source text not null check(proof_source in ('verified_form','verified_inbound')),
  proof_kind text not null check(proof_kind='explicit_opt_in'),
  proof_ref uuid not null unique,
  reviewed_by uuid not null,
  recorded_at timestamptz not null default clock_timestamp(),
  withdrawn_at timestamptz,
  withdrawn_by uuid,
  unique(id,destination_id),
  check ((withdrawn_at is null)=(withdrawn_by is null))
);
create unique index one_active_notice on private.notice_permissions(destination_id,scope)
  where withdrawn_at is null;

create table private.notice_deliveries (
  property_id uuid not null,
  approval_generation integer not null check(approval_generation>0),
  channel text not null check(channel='whatsapp_customers'),
  destination_id uuid not null,
  permission_id uuid not null,
  state text not null default 'blocked' check(state in ('blocked','cancelled')),
  created_at timestamptz not null default clock_timestamp(),
  cancelled_at timestamptz,
  primary key(property_id,approval_generation,channel,destination_id),
  foreign key(permission_id,destination_id) references private.notice_permissions(id,destination_id),
  check((state='cancelled')=(cancelled_at is not null))
);
create index notice_permission_delivery on private.notice_deliveries(permission_id) where state='blocked';
alter table private.notice_destinations enable row level security;
alter table private.notice_permissions enable row level security;
alter table private.notice_deliveries enable row level security;
revoke all on private.notice_destinations,private.notice_permissions,private.notice_deliveries
  from public,anon,authenticated,service_role;

create function public.record_notice_opt_in(p_subject uuid,p_scope text,p_source text,p_proof uuid,p_confirmed boolean)
returns uuid language plpgsql security definer set search_path='' as $$
declare dest uuid; prior private.notice_permissions%rowtype;
begin
  if auth.uid() is null or private.is_admin() is not true or not exists
     (select 1 from public.admin_users where user_id=auth.uid() and active) then
    raise exception 'Manager required' using errcode='42501';
  end if;
  if p_confirmed is not true or p_scope is distinct from 'whatsapp_listing_alerts'
     or p_subject is null or p_proof is null or p_source is null
     or p_source not in ('verified_form','verified_inbound') then
    raise exception 'Explicit evidence required' using errcode='22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended(p_subject::text, 1));
  insert into private.notice_destinations(subject) values(p_subject) on conflict(subject) do nothing;
  select id into strict dest from private.notice_destinations where subject=p_subject for update;
  select * into prior from private.notice_permissions where proof_ref=p_proof;
  if found then
    if prior.destination_id=dest and prior.withdrawn_at is null and prior.proof_source=p_source then
      return dest;
    end if;
    raise exception 'Evidence already used' using errcode='23505';
  end if;
  insert into private.notice_permissions(destination_id,scope,proof_source,proof_kind,proof_ref,reviewed_by)
    values(dest,p_scope,p_source,'explicit_opt_in',p_proof,auth.uid());
  return dest;
end $$;

create function public.withdraw_notice_opt_in(p_subject uuid)
returns boolean language plpgsql security definer set search_path='' as $$
declare dest uuid; permission uuid;
begin
  if auth.uid() is null or p_subject is null or
     (auth.uid()<>p_subject and not exists(select 1 from public.admin_users
      where user_id=auth.uid() and active and private.is_admin())) then
    raise exception 'Not authorized' using errcode='42501';
  end if;
  perform pg_advisory_xact_lock(hashtextextended(p_subject::text, 1));
  select id into dest from private.notice_destinations where subject=p_subject for update;
  update private.notice_permissions set withdrawn_at=clock_timestamp(),withdrawn_by=auth.uid()
    where destination_id=dest and withdrawn_at is null returning id into permission;
  update private.notice_deliveries set state='cancelled',cancelled_at=clock_timestamp()
    where permission_id=permission and state='blocked';
  return true;
end $$;

-- A withdrawal or removal cancels the old generation in the same transaction.
create function private.cancel_notice_generation() returns trigger
language plpgsql security definer set search_path='' as $$
begin
  if old.channel='whatsapp_customers' and (tg_op='DELETE' or new.state='cancelled'
      or old.approval_generation<>new.approval_generation) then
    update private.notice_deliveries set state='cancelled',cancelled_at=clock_timestamp()
      where property_id=old.property_id and approval_generation=old.approval_generation and state='blocked';
  end if;
  return null;
end $$;
revoke all on function private.cancel_notice_generation() from public,anon,authenticated,service_role;
create trigger cancel_notice_generation after update or delete on public.publication_jobs
for each row execute function private.cancel_notice_generation();

-- Explicit single-destination simulation. Nothing enumerates a contact list.
-- Recheck current approval and consent on every call, including replays.
create function public.check_notice_delivery(p_property uuid,p_generation integer,p_destination uuid,p_stage boolean)
returns text language plpgsql security definer set search_path='' as $$
declare approved timestamptz; permission uuid;
begin
  select approved_at into approved from public.properties where id=p_property and status='approved' for share;
  if approved is null or not exists(select 1 from public.publication_jobs
     where property_id=p_property and channel='whatsapp_customers'
       and approval_generation=p_generation and state='blocked') then return 'ineligible'; end if;
  perform id from private.notice_destinations where id=p_destination for update;
  select id into permission from private.notice_permissions where destination_id=p_destination
    and scope='whatsapp_listing_alerts' and withdrawn_at is null and recorded_at<=approved;
  if permission is null then return 'ineligible'; end if;
  if p_stage is true then
    insert into private.notice_deliveries(property_id,approval_generation,channel,destination_id,permission_id)
      values(p_property,p_generation,'whatsapp_customers',p_destination,permission)
      on conflict do nothing;
  end if;
  if exists(select 1 from private.notice_deliveries where property_id=p_property
    and approval_generation=p_generation and channel='whatsapp_customers' and destination_id=p_destination
    and permission_id=permission and state='blocked') then return 'blocked'; end if;
  return 'ineligible';
end $$;

revoke all on function public.record_notice_opt_in(uuid,text,text,uuid,boolean),
  public.withdraw_notice_opt_in(uuid),public.check_notice_delivery(uuid,integer,uuid,boolean)
  from public,anon,authenticated,service_role;
grant execute on function public.record_notice_opt_in(uuid,text,text,uuid,boolean),
  public.withdraw_notice_opt_in(uuid) to authenticated;
grant execute on function public.check_notice_delivery(uuid,integer,uuid,boolean) to service_role;
commit;
