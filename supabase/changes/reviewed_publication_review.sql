-- Review draft for ISOLATED Supabase CI ONLY. No remote deployment.
begin;
do $guard$
begin
  if current_setting('aqaba.isolated_ci',true) is distinct from 'yes'
     or inet_client_addr() is not null
     or to_regclass('public.whatsapp_messages') is null
     or to_regprocedure('public.store_whatsapp_intake(jsonb)') is null
     or to_regclass('public.publication_jobs') is not null then
    raise exception 'Requires a fresh isolated Supabase replay' using errcode='42501';
  end if;
end;
$guard$;

-- Private durable association prevents retries from generating multiple listings.
-- Keep a tombstone even if a linked property is deleted. Do not store message text.
create table private.whatsapp_draft_links (
  message_id uuid primary key,
  property_id uuid unique references public.properties(id) on delete set null,
  created_at timestamptz not null default now()
);
alter table private.whatsapp_draft_links enable row level security;
revoke all on private.whatsapp_draft_links from public, anon, authenticated, service_role;
grant select, insert on private.whatsapp_draft_links to authenticated;
create policy draft_link_read on private.whatsapp_draft_links for select to authenticated
  using ((select auth.uid()) is not null and private.is_admin());
create policy draft_link_insert on private.whatsapp_draft_links for insert to authenticated
  with check ((select auth.uid()) is not null and private.is_admin());

-- Manager explicitly reviews consent and types PUBLIC fields; never copy inbox text,
-- raw payload, sender ID, or media into the public listing automatically.
create function public.create_whatsapp_draft(
  p_message_id uuid,
  p_title text,
  p_property_type text,
  p_transaction_type text,
  p_neighborhood text,
  p_price_jod numeric,
  p_owner_name text,
  p_owner_phone text,
  p_permission_confirmed boolean,
  p_description text default null,
  p_area_sqm numeric default null,
  p_address_private text default null
) returns uuid
language plpgsql security invoker set search_path = ''
as $$
declare
  msg public.whatsapp_messages%rowtype;
  linked uuid;
  draft uuid;
begin
  if auth.uid() is null or not private.is_admin() then
    raise exception 'Manager required' using errcode='42501';
  end if;
  if p_permission_confirmed is distinct from true then
    raise exception 'Owner permission must be confirmed' using errcode='22023';
  end if;
  -- Serialize conversions for one stored message. Original source is immutable.
  select * into msg from public.whatsapp_messages where id=p_message_id for update;
  if not found or msg.source_account_id is null then
    raise exception 'Incoming provider message not found' using errcode='22023';
  end if;
  select property_id into linked from private.whatsapp_draft_links where message_id=p_message_id;
  if found then
    if linked is null then
      raise exception 'Previous draft was removed; review separately' using errcode='23505';
    end if;
    return linked;
  end if;
  if msg.property_id is not null or msg.processing_status not in ('received','processing','failed') then
    raise exception 'Message already resolved' using errcode='23505';
  end if;
  if p_title is null or pg_catalog.char_length(pg_catalog.btrim(p_title)) not between 1 and 120
     or p_property_type is null or p_property_type not in ('land','apartment','shop')
     or p_transaction_type is null or p_transaction_type not in ('sale','rent')
     or p_neighborhood is null or pg_catalog.char_length(pg_catalog.btrim(p_neighborhood)) not between 1 and 80
     or p_price_jod is null or not (p_price_jod > 0 and p_price_jod < 100000000000)
     or (p_area_sqm is not null and not (p_area_sqm > 0 and p_area_sqm < 10000000000))
     or p_owner_name is null or pg_catalog.char_length(pg_catalog.btrim(p_owner_name)) not between 1 and 120
     or p_owner_phone is null or p_owner_phone !~ '^[+0-9 ()-]{7,25}$'
     or pg_catalog.char_length(pg_catalog.regexp_replace(p_owner_phone,'[^0-9]','','g')) not between 7 and 15
     or pg_catalog.char_length(coalesce(p_description,''))>4000
     or pg_catalog.char_length(coalesce(p_address_private,''))>500
  then raise exception 'Invalid reviewed listing details' using errcode='22023'; end if;
  insert into public.properties
    (title,property_type,transaction_type,region,neighborhood,price_jod,owner_contact_name,
      owner_contact_phone,description,area_sqm,address_private,status,submission_source)
    values (pg_catalog.btrim(p_title),p_property_type,p_transaction_type,'العقبة',
      pg_catalog.btrim(p_neighborhood),p_price_jod,pg_catalog.btrim(p_owner_name),
      pg_catalog.btrim(p_owner_phone),nullif(pg_catalog.btrim(p_description),''),
      p_area_sqm,nullif(pg_catalog.btrim(p_address_private),''),'pending','whatsapp')
    returning id into draft;
  insert into private.whatsapp_draft_links(message_id,property_id) values(p_message_id,draft);
  update public.whatsapp_messages set property_id=draft,processing_status='processed',
    processed_at=pg_catalog.now(),processing_error=null where id=p_message_id;
  return draft;
end;
$$;
revoke all on function public.create_whatsapp_draft(uuid,text,text,text,text,numeric,text,text,boolean,text,numeric,text)
  from public, anon, authenticated, service_role;
grant execute on function public.create_whatsapp_draft(uuid,text,text,text,text,numeric,text,text,boolean,text,numeric,text)
  to authenticated;

-- No payloads, contact details or recipients in this queue. A future authorized
-- dispatcher must recheck approval, use public fields and consent, and implement
-- provider-specific idempotency and delivery receipts. There is NO sender here.
create table public.publication_jobs (
  property_id uuid not null references public.properties(id) on delete cascade,
  channel text not null check (channel in ('website','facebook','whatsapp_groups','whatsapp_customers')),
  state text not null,
  approval_generation integer not null default 1 check (approval_generation > 0),
  approved_by uuid not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key(property_id,channel),
  check(state='cancelled' or (channel='website' and state='published')
     or (channel in ('facebook','whatsapp_groups') and state='manual_share')
     or (channel='whatsapp_customers' and state='blocked'))
);
alter table public.publication_jobs enable row level security;
revoke all on public.publication_jobs from public, anon, authenticated, service_role;
grant select on public.publication_jobs to authenticated;
create policy managers_read_publication_jobs on public.publication_jobs
  for select to authenticated using ((select auth.uid()) is not null and private.is_admin());

-- Trigger-owned queue writes are atomic with approval. This private definer is
-- not an RPC: it is callable only by the trigger, explicitly checks caller
-- identity and active manager authorization, and never executes outbound I/O.
create function private.sync_publication_jobs() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op='INSERT' then
    if new.status='approved' then
      raise exception 'Create a pending listing first' using errcode='42501';
    end if;
    return new;
  end if;
  if old.status is not distinct from new.status then return new; end if;
  if new.status='approved' then
    if old.status <> 'pending' or auth.uid() is null or not private.is_admin() then
      raise exception 'Active manager must approve a pending listing' using errcode='42501';
    end if;
    new.approved_at:=pg_catalog.now();
    new.published_at:=new.approved_at;
    insert into public.publication_jobs (property_id,channel,state,approved_by)
      values(new.id,'website','published',auth.uid()),
            (new.id,'facebook','manual_share',auth.uid()),
            (new.id,'whatsapp_groups','manual_share',auth.uid()),
            (new.id,'whatsapp_customers','blocked',auth.uid())
      on conflict (property_id,channel) do update set
        state=excluded.state,approved_by=excluded.approved_by,
        approval_generation=public.publication_jobs.approval_generation+1,
        updated_at=pg_catalog.now();
  elsif old.status='approved' then
    if auth.uid() is null or not private.is_admin() then
      raise exception 'Active manager must withdraw an approved listing' using errcode='42501';
    end if;
    update public.publication_jobs set state='cancelled',updated_at=pg_catalog.now()
      where property_id=old.id;
  end if;
  return new;
end;
$$;
revoke all on function private.sync_publication_jobs() from public, anon, authenticated, service_role;
create trigger property_publication_jobs before insert or update of status on public.properties
for each row execute function private.sync_publication_jobs();

commit;
