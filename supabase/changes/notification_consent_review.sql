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

-- CI-only simulation journal. Not exposed through PostgREST or granted to workers.
create table private.notice_simulations (
  attempt_id uuid primary key default gen_random_uuid(),
  property_id uuid not null,
  approval_generation integer not null,
  channel text not null check(channel='whatsapp_customers'),
  destination_id uuid not null,
  ordinal integer not null check(ordinal between 1 and 3),
  state text not null check(state in ('prepared','unknown','known_failure','simulated_success','cancelled')),
  simulated_receipt uuid unique,
  prepared_at timestamptz not null default clock_timestamp(),
  updated_at timestamptz not null default clock_timestamp(),
  unique(property_id,approval_generation,channel,destination_id,ordinal),
  foreign key(property_id,approval_generation,channel,destination_id)
    references private.notice_deliveries(property_id,approval_generation,channel,destination_id),
  check((state='simulated_success')=(simulated_receipt is not null))
);
create unique index one_unresolved_simulation on private.notice_simulations
  (property_id,approval_generation,channel,destination_id) where state<>'known_failure';
alter table private.notice_simulations enable row level security;
revoke all on private.notice_simulations from public,anon,authenticated,service_role;

create function private.stop_notice_simulation() returns trigger
language plpgsql set search_path='' as $$
begin
  -- An attempt already started may have succeeded. Never rewrite it as unsent.
  update private.notice_simulations set state='cancelled',updated_at=clock_timestamp()
    where property_id=new.property_id and approval_generation=new.approval_generation
      and channel=new.channel and destination_id=new.destination_id and state='prepared';
  return null;
end $$;
revoke all on function private.stop_notice_simulation() from public,anon,authenticated,service_role;
create trigger stop_notice_simulation after update of state on private.notice_deliveries
  for each row when (new.state='cancelled') execute function private.stop_notice_simulation();

create function private.simulate_notice(p_property uuid,p_generation integer,p_destination uuid,
    p_action text,p_attempt uuid default null,p_receipt uuid default null)
returns jsonb language plpgsql security invoker set search_path='' as $$
declare
  prior private.notice_simulations%rowtype;
  eligible boolean;
begin
  -- The existing barrier locks property then destination. Do not hold locks
  -- during provider simulation. Resolving an unknown is strictly readback.
  eligible:=public.check_notice_delivery(p_property,p_generation,p_destination,false)='blocked';
  perform 1 from private.notice_deliveries where property_id=p_property
    and approval_generation=p_generation and destination_id=p_destination
    and channel='whatsapp_customers' for update;
  if not found then return '{"state":"ineligible"}'; end if;
  select * into prior from private.notice_simulations where property_id=p_property
    and approval_generation=p_generation and destination_id=p_destination
    and channel='whatsapp_customers' order by ordinal desc limit 1 for update;
  if p_action='inspect' then
    return jsonb_build_object('state',coalesce(prior.state,'none'),'attempt',prior.attempt_id,
                              'ordinal',prior.ordinal,'receipt',prior.simulated_receipt);
  end if;
  if p_action in ('prepare','start') and not eligible then return '{"state":"ineligible"}'; end if;
  if p_action='prepare' then
    if prior.attempt_id is not null and (prior.state<>'known_failure' or prior.ordinal>=3
       or prior.attempt_id is distinct from p_attempt) then return '{"state":"refused"}'; end if;
    if prior.attempt_id is null and p_attempt is not null then return '{"state":"refused"}'; end if;
    insert into private.notice_simulations(property_id,approval_generation,channel,destination_id,ordinal,state)
      values(p_property,p_generation,'whatsapp_customers',p_destination,coalesce(prior.ordinal,0)+1,'prepared')
      returning * into prior;
  elsif p_attempt is null or prior.attempt_id is distinct from p_attempt then
    return '{"state":"refused"}';
  elsif p_action='start' and prior.state='prepared' then
    -- Persist uncertainty BEFORE the fake call. Only this transition wins.
    update private.notice_simulations set state='unknown',updated_at=clock_timestamp()
      where attempt_id=p_attempt;
    return '{"state":"started"}';
  elsif prior.state='unknown' and ((p_action='simulated_success' and p_receipt is not null)
      or (p_action='known_failure' and p_receipt is null)) then
    update private.notice_simulations set state=p_action,simulated_receipt=p_receipt,updated_at=clock_timestamp()
      where attempt_id=p_attempt returning * into prior;
  else
    return '{"state":"refused"}';
  end if;
  return jsonb_build_object('state',prior.state,'attempt',prior.attempt_id,'ordinal',prior.ordinal);
end $$;
revoke all on function private.simulate_notice(uuid,integer,uuid,text,uuid,uuid)
  from public,anon,authenticated,service_role;
commit;
