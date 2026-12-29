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
  property_id uuid references public.properties(id) on delete set null,
  group_id uuid not null,
  request_digest bytea not null,
  media_digest bytea unique,
  reviewed_by uuid not null default auth.uid(),
  consent_kind text not null check (consent_kind in ('written','verbal','documented')),
  created_at timestamptz not null default now()
);
create index draft_group_idx on private.whatsapp_draft_links(group_id);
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
  p_messages uuid[],
  p_group_confirmed boolean,
  p_consent_kind text,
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
  ids uuid[];
  n int := cardinality(p_messages);
  affected int;
  fingerprint bytea;
  prior private.whatsapp_draft_links%rowtype;
  draft uuid;
begin
  if auth.uid() is null or private.is_admin() is not true
     or not exists(select 1 from public.admin_users where user_id=auth.uid() and active is true) then
    raise exception 'Manager required' using errcode='42501';
  end if;
  if p_permission_confirmed is distinct from true then
    raise exception 'Owner permission must be confirmed' using errcode='22023';
  end if;
  if p_group_confirmed is not true or p_consent_kind is null
     or p_consent_kind not in ('written','verbal','documented')
     or n is null or n not between 1 and 20 or array_ndims(p_messages)<>1 then
    raise exception 'Invalid group or consent' using errcode='22023';
  end if;
  select array_agg(distinct x order by x) into ids from unnest(p_messages) x where x is not null;
  if cardinality(ids) is distinct from n then
    raise exception 'Duplicate or missing source' using errcode='22023';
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
  fingerprint:=sha256(convert_to(jsonb_build_array(p_title,p_property_type,p_transaction_type,
    p_neighborhood,p_price_jod,p_owner_name,p_owner_phone,p_description,p_area_sqm,
    p_address_private,p_consent_kind)::text,'UTF8'));
  -- Lock before consulting the durable links, always in UUID order.
  perform id from public.whatsapp_messages where id=any(ids) order by id for update;
  get diagnostics affected=row_count;
  if affected<>n then raise exception 'Missing source' using errcode='22023'; end if;
  select * into prior from private.whatsapp_draft_links where message_id=any(ids) limit 1;
  if found then
    if prior.property_id is null or prior.request_digest<>fingerprint
       or ids is distinct from (select array_agg(message_id order by message_id)
         from private.whatsapp_draft_links where group_id=prior.group_id) then
      raise exception 'Conflicting or removed draft' using errcode='23505';
    end if;
    return prior.property_id;
  end if;
  -- Installed by whatsapp_media_review.sql in the same isolated replay.
  -- Revalidate the entire selection inside this transaction. No transcript is copied.
  perform public.preview_wa_audio(ids,p_group_confirmed);
  insert into public.properties
    (title,property_type,transaction_type,region,neighborhood,price_jod,owner_contact_name,
      owner_contact_phone,description,area_sqm,address_private,status,submission_source)
    values (pg_catalog.btrim(p_title),p_property_type,p_transaction_type,'العقبة',
      pg_catalog.btrim(p_neighborhood),p_price_jod,pg_catalog.btrim(p_owner_name),
      pg_catalog.btrim(p_owner_phone),nullif(pg_catalog.btrim(p_description),''),
      p_area_sqm,nullif(pg_catalog.btrim(p_address_private),''),'pending','whatsapp')
    returning id into draft;
  insert into private.whatsapp_draft_links(message_id,property_id,group_id,request_digest,consent_kind,media_digest)
    select id,draft,draft,fingerprint,p_consent_kind,
      case when source_media_id is not null then sha256(convert_to(jsonb_build_array(
        source_account_id,source_phone_number_id,sender_phone,source_media_id)::text,'UTF8')) end
    from public.whatsapp_messages where id=any(ids) order by id;
  get diagnostics affected=row_count;
  if affected<>n then raise exception 'Incomplete linkage'; end if;
  update public.whatsapp_messages set property_id=draft,processing_status='processed',
    processed_at=pg_catalog.now(),processing_error=null where id=any(ids) and property_id is null and processing_status in ('received','processing','failed');
  get diagnostics affected=row_count;
  if affected<>n then raise exception 'Incomplete conversion'; end if;
  return draft;
end;
$$;
revoke all on function public.create_whatsapp_draft(uuid[],boolean,text,text,text,text,text,numeric,text,text,boolean,text,numeric,text)
  from public, anon, authenticated, service_role;
grant execute on function public.create_whatsapp_draft(uuid[],boolean,text,text,text,text,text,numeric,text,text,boolean,text,numeric,text)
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
