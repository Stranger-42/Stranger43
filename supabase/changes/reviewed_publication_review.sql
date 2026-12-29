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

-- Exercise the upgrade from the historical three-type replay without replacing rows.
alter table public.properties add constraint properties_type_villa_check
  check (property_type in ('land','apartment','shop','villa')) not valid;
alter table public.buyer_requests add constraint buyer_requests_type_villa_check
  check (property_type in ('land','apartment','shop','villa')) not valid;
alter table public.properties validate constraint properties_type_villa_check;
alter table public.buyer_requests validate constraint buyer_requests_type_villa_check;
alter table public.properties drop constraint properties_property_type_check;
alter table public.buyer_requests drop constraint buyer_requests_property_type_check;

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
     or p_property_type is null or p_property_type not in ('land','apartment','shop','villa')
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

-- Keep generation numbers monotonic even across deletion and UUID reuse.
create table private.approval_generations (
  property_id uuid primary key, generation bigint not null
);
alter table private.approval_generations enable row level security;
revoke all on private.approval_generations from public,anon,authenticated,service_role;

-- Only the locked RPC can create this one-use authorization. No session flag.
create table private.review_authorizations (
  listing uuid primary key, reviewer uuid not null, revision timestamptz not null
);
alter table private.review_authorizations enable row level security;
revoke all on private.review_authorizations from public,anon,authenticated,service_role;

create function public.approve_reviewed_property(p_listing uuid,p_expected timestamptz)
returns boolean language plpgsql security definer set search_path='' as $$
declare reviewer uuid := auth.uid();
begin
  if reviewer is null or not exists (
    select 1 from public.admin_users where user_id=reviewer and active for share
  ) or private.is_admin() is not true then
    raise exception 'Active manager required' using errcode='42501';
  end if;
  perform 1 from public.properties where id=p_listing and status='pending'
    and updated_at=p_expected for update;
  if not found then return false; end if;
  insert into private.review_authorizations values(p_listing,reviewer,p_expected);
  update public.properties set status='approved',admin_notes=null where id=p_listing;
  if not found or exists(select 1 from private.review_authorizations where listing=p_listing) then
    raise exception 'Incomplete review';
  end if;
  return true;
end $$;
revoke all on function public.approve_reviewed_property(uuid,timestamptz)
  from public,anon,authenticated,service_role;
grant execute on function public.approve_reviewed_property(uuid,timestamptz) to authenticated;


-- Trigger-owned queue writes are atomic with approval. This private definer is
-- not an RPC: it is callable only by the trigger, explicitly checks caller
-- identity and active manager authorization, and never executes outbound I/O.
create function private.sync_publication_jobs() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  internal_fields text[] := array['broker_id','address_private','owner_contact_name','owner_contact_phone','owner_contact_email','admin_notes','status',
    'approved_at','published_at','updated_at'];
  next_generation bigint;
begin
  if tg_op='INSERT' then
    new.updated_at:=clock_timestamp();
    if new.status='approved' then
      raise exception 'Create a pending listing first' using errcode='42501';
    end if;
    return new;
  end if;
  if new.id is distinct from old.id then
    raise exception 'Immutable property identity' using errcode='23514';
  end if;
  if old.status='approved' or new.status='approved' then
    if auth.uid() is null or not exists(select 1 from public.admin_users where user_id=auth.uid() and active) then
      raise exception 'Active manager required' using errcode='42501';
    end if;
    if (to_jsonb(new)-internal_fields) is distinct from (to_jsonb(old)-internal_fields) then
      raise exception 'Withdraw before editing and review separately' using errcode='23514';
    end if;
    if old.status='approved' and new.status='approved' then
      new.approved_at:=old.approved_at;
      new.published_at:=old.published_at;
      new.updated_at:=old.updated_at;
    end if;
  end if;
  if new.status<>'approved' or old.status<>'approved' then new.updated_at:=greatest(clock_timestamp(),old.updated_at+interval '1 microsecond'); end if;
  if old.status is not distinct from new.status then return new; end if;
  if new.status='approved' then
    if old.status <> 'pending' or auth.uid() is null or not private.is_admin() then
      raise exception 'Active manager must approve a pending listing' using errcode='42501';
    end if;
    delete from private.review_authorizations
      where listing=old.id and reviewer=auth.uid() and revision=old.updated_at;
    if not found then
      raise exception 'Reviewed revision required' using errcode='42501';
    end if;
    new.approved_at:=pg_catalog.now();
    new.published_at:=new.approved_at;
    insert into private.approval_generations as g(property_id,generation) values(new.id,1)
      on conflict(property_id) do update set generation=g.generation+1 returning generation into next_generation;
    insert into public.publication_jobs (property_id,channel,state,approved_by,approval_generation)
      values(new.id,'website','published',auth.uid(),next_generation),
            (new.id,'facebook','manual_share',auth.uid(),next_generation),
            (new.id,'whatsapp_groups','manual_share',auth.uid(),next_generation),
            (new.id,'whatsapp_customers','blocked',auth.uid(),next_generation)
      on conflict (property_id,channel) do update set
        state=excluded.state,approved_by=excluded.approved_by,
        approval_generation=excluded.approval_generation,
        updated_at=pg_catalog.now();
  elsif old.status='approved' then
    if auth.uid() is null or not private.is_admin() then
      raise exception 'Active manager must withdraw an approved listing' using errcode='42501';
    end if;
    new.approved_at:=null;
    new.published_at:=null;
    update public.publication_jobs set state='cancelled',updated_at=pg_catalog.now()
      where property_id=old.id;
  end if;
  return new;
end;
$$;
revoke all on function private.sync_publication_jobs() from public, anon, authenticated, service_role;
create trigger zz_property_publication_jobs before insert or update on public.properties
for each row execute function private.sync_publication_jobs();

-- Serialize metadata edits with approval. Touch the pending listing so a
-- stale review cannot authorize a changed image set through the review UI.
create function private.guard_listing_image() returns trigger
language plpgsql security definer set search_path='' as $$
declare
  pid uuid;
  phase text;
begin
  if tg_op='UPDATE' and (old.property_id,old.bucket_id,old.object_path,old.id)
      is distinct from (new.property_id,new.bucket_id,new.object_path,new.id) then
    raise exception 'Detach before replacing an image' using errcode='23514';
  end if;
  pid:=case when tg_op='DELETE' then old.property_id else new.property_id end;
  select status into phase from public.properties where id=pid for update;
  if not found and tg_op='DELETE' then return old; end if; -- authorized parent cascade
  if phase is distinct from 'pending' then
    raise exception 'Only pending images may change' using errcode='23514';
  end if;
  if tg_op<>'DELETE' and (new.bucket_id<>'property-images'
      or new.object_path !~ ('^incoming/'||pid::text||'/[a-f0-9]{32}[.](jpg|jpeg|png|webp)$')
      or not exists(select 1 from storage.objects where bucket_id=new.bucket_id and name=new.object_path)) then
    raise exception 'Missing or invalid image' using errcode='23514';
  end if;
  update public.properties set updated_at=clock_timestamp() where id=pid;
  if tg_op='DELETE' then return old; end if;
  return new;
end $$;
revoke all on function private.guard_listing_image() from public,anon,authenticated,service_role;
create trigger guard_listing_image before insert or update or delete on public.property_images
for each row execute function private.guard_listing_image();

-- A file cannot change while attached, even when pending. Remove the
-- metadata first and upload replacements under a new random name.
create function private.unattached_listing_object(path text, removing boolean) returns boolean
language plpgsql volatile security definer set search_path='' as $$
declare phase text;
begin
  if path !~ '^incoming/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[a-f0-9]{32}[.](jpg|jpeg|png|webp)$' then
    return false;
  end if;
  select status into phase from public.properties where id=split_part(path,'/',2)::uuid for update;
  if not found then return removing and private.is_admin(); end if;
  return phase='pending' and not exists(select 1 from public.property_images
    where bucket_id='property-images' and object_path=path);
end $$;
revoke all on function private.unattached_listing_object(text,boolean) from public;
grant execute on function private.unattached_listing_object(text,boolean) to anon,authenticated;
create policy listing_file_insert on storage.objects as restrictive for insert to anon,authenticated
  with check (bucket_id<>'property-images' or private.unattached_listing_object(name,false));
create policy listing_file_update on storage.objects as restrictive for update to anon,authenticated
  using (bucket_id<>'property-images') with check (bucket_id<>'property-images');
create policy listing_file_delete on storage.objects as restrictive for delete to anon,authenticated
  using (bucket_id<>'property-images' or private.unattached_listing_object(name,true));
create policy listing_file_read on storage.objects as restrictive for select to anon
  using (bucket_id<>'property-images' or exists(select 1 from public.property_images pi
    where pi.bucket_id='property-images' and pi.object_path=storage.objects.name));
-- Private append-only decisions. Never join the private estimate into public searches.
create table private.valuation_decisions (
  listing uuid not null references public.properties(id) on delete cascade,
  version bigint not null,
  amount bigint not null check(amount between 1 and 99999999999),
  notes text not null check(length(notes)<=1000),
  snapshot bigint,
  action text not null check(action in ('save','show','hide','withdraw')),
  reviewer uuid not null default auth.uid(),
  decided_at timestamptz not null default clock_timestamp(),
  primary key(listing,version)
);
alter table private.valuation_decisions enable row level security;
revoke all on private.valuation_decisions from public,anon,authenticated,service_role;

create function public.review_valuation(p_listing uuid,p_expected timestamptz,
  p_action text default 'read',p_version bigint default null,p_amount bigint default null,
  p_notes text default null) returns jsonb
language plpgsql security definer set search_path='' as $$
declare v private.valuation_decisions%rowtype; state text;
begin
  if auth.uid() is null or not exists(select from public.admin_users
    where user_id=auth.uid() and active for share) or private.is_admin() is not true then
    raise exception 'Manager required' using errcode='42501';
  end if;
  select status into state from public.properties where id=p_listing
    and updated_at=p_expected and status in ('pending','approved') for update;
  if not found then raise exception 'Stale listing' using errcode='PT409'; end if;
  select * into v from private.valuation_decisions where listing=p_listing order by version desc limit 1;
  v.version:=coalesce(v.version,0);
  if p_action='read' then
    return jsonb_build_object('version',v.version,'amount',v.amount,'notes',v.notes,
      'snapshot',v.snapshot,'action',v.action,'decided_at',v.decided_at);
  end if;
  if p_version is distinct from v.version then raise exception 'Stale decision' using errcode='PT409'; end if;
  if p_action='save' then
    v.amount:=p_amount;
    v.notes:=coalesce(p_notes,'');
    if state='pending' then v.snapshot:=null; end if;
  elsif state='pending' and p_action in ('show','hide') and v.amount is not null
        and p_amount is null and p_notes is null then
    v.snapshot:=case when p_action='show' then v.amount end;
  else raise exception 'Invalid decision' using errcode='22023'; end if;
  insert into private.valuation_decisions(listing,version,amount,notes,snapshot,action)
    values(p_listing,v.version+1,v.amount,v.notes,v.snapshot,p_action);
  if state='pending' then
    update public.properties set updated_at=clock_timestamp() where id=p_listing;
  end if;
  return 'true'::jsonb;
end $$;
revoke all on function public.review_valuation(uuid,timestamptz,text,bigint,bigint,text)
  from public,anon,authenticated,service_role;
grant execute on function public.review_valuation(uuid,timestamptz,text,bigint,bigint,text) to authenticated;

create function private.reset_valuation() returns trigger language plpgsql security definer set search_path='' as $$
begin
  insert into private.valuation_decisions(listing,version,amount,notes,snapshot,action)
    select new.id,version+1,amount,notes,null,'withdraw' from
      (select * from private.valuation_decisions where listing=new.id order by version desc limit 1) v
    where snapshot is not null;
  return new;
end $$;
revoke all on function private.reset_valuation() from public,anon,authenticated,service_role;
create trigger reset_valuation after update on public.properties for each row
  when (old.status<>new.status and new.status<>'approved') execute function private.reset_valuation();

create function private.visible_valuation(pid uuid) returns bigint language sql stable
security definer set search_path='' as $$
  select d.snapshot from private.valuation_decisions d join public.properties p on p.id=d.listing
    where p.id=pid and p.status='approved' order by d.version desc limit 1
$$;
revoke all on function private.visible_valuation(uuid) from public,service_role;
grant execute on function private.visible_valuation(uuid) to anon,authenticated;
create or replace view public.published_properties with (security_invoker=true) as
select id, listing_number, title, description, property_type, transaction_type,
  region, neighborhood, price_jod, area_sqm, bedrooms, bathrooms, floor,
  building_floors, land_zoning, status, submitted_at, approved_at,
  published_at, created_at, updated_at, private.visible_valuation(id) as disclosed_value_jod
from public.properties where status='approved';

-- One current selection per request. No customer data in listings or queues.
alter table public.buyer_requests
  add column matched_listing uuid,
  add column matched_generation integer,
  add constraint buyer_selection_pair check (
    (status='matched' and matched_listing is not null and matched_generation is not null)
    or (status<>'matched' and matched_listing is null and matched_generation is null));
create index buyer_match_listing on public.buyer_requests(matched_listing) where matched_listing is not null;

create function public.buyer_candidates(p_request uuid)
returns table(listing uuid, generation integer, number_label text, title text, price numeric, sqm numeric)
language plpgsql stable security invoker set search_path='' as $$
begin
  if auth.uid() is null or private.is_admin() is not true or not exists(
    select from public.admin_users where user_id=auth.uid() and active
  ) then raise exception 'Manager required' using errcode='42501'; end if;
  return query
    select p.id,j.approval_generation,p.listing_number::text,p.title,p.price_jod,p.area_sqm
    from public.buyer_requests r
    join public.properties p on p.region=r.region and p.property_type=r.property_type
      and p.transaction_type=r.transaction_type
    join public.publication_jobs j on j.property_id=p.id and j.channel='website' and j.state='published'
    where r.id=p_request and r.status='pending' and p.status='approved' and p.published_at is not null
      and (r.neighborhood is null or p.neighborhood=r.neighborhood)
      and (r.budget_min_jod is null or p.price_jod>=r.budget_min_jod)
      and (r.budget_max_jod is null or p.price_jod<=r.budget_max_jod)
      and (r.area_min_sqm is null or p.area_sqm>=r.area_min_sqm)
      and (r.area_max_sqm is null or p.area_sqm<=r.area_max_sqm)
    order by p.published_at desc,p.id;
end $$;
revoke all on function public.buyer_candidates(uuid) from public,anon,service_role;
grant execute on function public.buyer_candidates(uuid) to authenticated;

create function private.check_buyer_selection() returns trigger language plpgsql
security definer set search_path='' as $$
begin
  if new.status='matched' then
    if tg_op='INSERT' or old.status<>'pending' or
       (to_jsonb(new)-array['matched_listing','matched_generation','status']) is distinct from
       (to_jsonb(old)-array['matched_listing','matched_generation','status']) then
      raise exception 'Select separately on a pending request' using errcode='PT409';
    end if;
    -- Do not wait behind a withdrawal holding the property lock.
    perform 1 from public.properties where id=new.matched_listing and status='approved' for share nowait;
    if not found or not exists(select from public.buyer_candidates(old.id)
        where listing=new.matched_listing and generation=new.matched_generation) then
      raise exception 'Stale or incompatible match' using errcode='PT409';
    end if;
  else
    new.matched_listing:=null;
    new.matched_generation:=null;
  end if;
  return new;
end $$;
revoke all on function private.check_buyer_selection() from public,anon,authenticated,service_role;
create trigger check_buyer_selection before insert or update on public.buyer_requests
  for each row execute function private.check_buyer_selection();

create function private.clear_buyer_selection() returns trigger language plpgsql
security definer set search_path='' as $$
begin
  if tg_op='DELETE' or (old.status='approved' and new.status<>'approved') then
    update public.buyer_requests set status='pending' where matched_listing=old.id;
  end if;
  return null;
end $$;
revoke all on function private.clear_buyer_selection() from public,anon,authenticated,service_role;
create trigger clear_buyer_selection after update or delete on public.properties
  for each row execute function private.clear_buyer_selection();

commit;
