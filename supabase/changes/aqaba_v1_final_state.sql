-- Aqaba Real Estate v1 final-state reference.
-- Prerequisite: the base ACT/Aqaba schema from initial_real_estate_schema exists.
-- This is a consolidated reference snapshot, not a replacement for the recorded
-- Supabase migration history. Apply changes through reviewed migrations only.

create schema if not exists private;
revoke all on schema private from public;
grant usage on schema private to anon, authenticated;

create or replace function private.is_admin()
returns boolean language sql stable security definer
set search_path = pg_catalog, public, auth
as $$
  select exists (
    select 1 from public.admin_users au
    where au.user_id = auth.uid() and au.active = true
  ) or (
    lower(coalesce(auth.jwt() ->> 'email', '')) = 'amerbasuoni13@gmail.com'
    and not exists (select 1 from public.admin_users au where au.user_id = auth.uid())
  );
$$;

create or replace function private.is_pending_property(p_property_id uuid)
returns boolean language sql stable security definer
set search_path = pg_catalog, public
as $$
  select exists (
    select 1 from public.properties p
    where p.id = p_property_id and p.status = 'pending'
  );
$$;

create or replace function private.is_approved_property(p_property_id uuid)
returns boolean language sql stable security definer
set search_path = pg_catalog, public
as $$
  select exists (
    select 1 from public.properties p
    where p.id = p_property_id and p.status = 'approved'
  );
$$;

revoke all on function private.is_admin() from public;
revoke all on function private.is_pending_property(uuid) from public;
revoke all on function private.is_approved_property(uuid) from public;
grant execute on function private.is_admin() to anon, authenticated;
grant execute on function private.is_pending_property(uuid) to anon, authenticated;
grant execute on function private.is_approved_property(uuid) to anon, authenticated;

alter table public.properties
  add column if not exists owner_contact_name text,
  add column if not exists owner_contact_phone text,
  add column if not exists owner_contact_email text;

create table if not exists public.buyer_requests (
  id uuid primary key default gen_random_uuid(),
  buyer_name text not null,
  buyer_phone text not null,
  buyer_email text,
  property_type text not null check (property_type in ('land','apartment','shop')),
  transaction_type text not null check (transaction_type in ('sale','rent')),
  region text not null default 'العقبة' check (region = 'العقبة'),
  neighborhood text,
  budget_min_jod numeric check (budget_min_jod is null or budget_min_jod >= 0),
  budget_max_jod numeric check (budget_max_jod is null or budget_max_jod >= 0),
  area_min_sqm numeric check (area_min_sqm is null or area_min_sqm > 0),
  area_max_sqm numeric check (area_max_sqm is null or area_max_sqm > 0),
  details text,
  status text not null default 'pending' check (status in ('pending','matched','closed')),
  created_at timestamptz not null default now(),
  constraint buyer_budget_range_valid check (budget_min_jod is null or budget_max_jod is null or budget_max_jod >= budget_min_jod),
  constraint buyer_area_range_valid check (area_min_sqm is null or area_max_sqm is null or area_max_sqm >= area_min_sqm)
);

alter table public.buyer_requests enable row level security;

-- Admin membership is based on active rows, not user-editable metadata.
drop policy if exists "Admins manage admin users" on public.admin_users;
drop policy if exists "Admins read admin users" on public.admin_users;
drop policy if exists "Admins insert admin users" on public.admin_users;
drop policy if exists "Admins update admin users" on public.admin_users;
drop policy if exists "Admins delete admin users" on public.admin_users;
create policy "Admins read admin users" on public.admin_users for select to authenticated
using (private.is_admin() or user_id = (select auth.uid()));
create policy "Admins insert admin users" on public.admin_users for insert to authenticated
with check (private.is_admin());
create policy "Admins update admin users" on public.admin_users for update to authenticated
using (private.is_admin()) with check (private.is_admin());
create policy "Admins delete admin users" on public.admin_users for delete to authenticated
using (private.is_admin());

drop policy if exists "Admins manage properties" on public.properties;
create policy "Admins manage properties" on public.properties for all to authenticated
using (private.is_admin()) with check (private.is_admin());

drop policy if exists "Public can submit property for review" on public.properties;
create policy "Public can submit property for review" on public.properties for insert to anon
with check (
  status = 'pending' and nullif(btrim(title), '') is not null
  and nullif(btrim(owner_contact_phone), '') is not null
  and nullif(btrim(region), '') is not null
);

drop policy if exists "Public read approved properties" on public.properties;
create policy "Public read approved properties" on public.properties for select to anon
using (status = 'approved');

revoke select on public.properties from anon, authenticated;
grant select (
  id, listing_number, title, description, property_type, transaction_type,
  region, neighborhood, price_jod, area_sqm, bedrooms, bathrooms, floor,
  building_floors, land_zoning, status, submitted_at, approved_at,
  published_at, created_at, updated_at
) on public.properties to anon, authenticated;
grant select, insert, update, delete on public.properties to authenticated;
grant insert (
  id, title, description, property_type, transaction_type, region, neighborhood,
  price_jod, area_sqm, bedrooms, bathrooms, floor, building_floors, land_zoning,
  address_private, owner_contact_name, owner_contact_phone, owner_contact_email
) on public.properties to anon;

create or replace view public.published_properties
with (security_invoker = true) as
select
  id, listing_number, title, description, property_type, transaction_type,
  region, neighborhood, price_jod, area_sqm, bedrooms, bathrooms, floor,
  building_floors, land_zoning, status, submitted_at, approved_at,
  published_at, created_at, updated_at
from public.properties where status = 'approved';
revoke all on public.published_properties from public;
grant select on public.published_properties to anon, authenticated;

drop policy if exists "Admins manage property images" on public.property_images;
create policy "Admins manage property images" on public.property_images for all to authenticated
using (private.is_admin()) with check (private.is_admin());

drop policy if exists "Public can attach pending property images" on public.property_images;
create policy "Public can attach pending property images" on public.property_images for insert to anon
with check (
  bucket_id = 'property-images'
  and private.is_pending_property(property_id)
  and (storage.foldername(object_path))[1] = 'incoming'
  and (storage.foldername(object_path))[2] = property_id::text
);

drop policy if exists "Public read images of approved properties" on public.property_images;
create policy "Public read images of approved properties" on public.property_images for select to anon
using (
  exists (
    select 1 from public.properties p
    where p.id = property_images.property_id and p.status = 'approved'
  )
);

grant select (property_id, bucket_id, object_path, is_cover, sort_order, alt_text)
on public.property_images to anon;
grant select, insert, update, delete on public.property_images to authenticated;
grant insert (property_id, bucket_id, object_path, is_cover, sort_order, alt_text)
on public.property_images to anon;

create or replace view public.published_property_images
with (security_invoker = true) as
select property_id, object_path, is_cover, sort_order, alt_text
from public.property_images where bucket_id = 'property-images';
revoke all on public.published_property_images from public;
grant select on public.published_property_images to anon, authenticated;

grant insert (property_id, customer_name, customer_phone, message, source)
on public.property_inquiries to anon;

drop policy if exists "Admins manage brokers" on public.brokers;
create policy "Admins manage brokers" on public.brokers for all to authenticated
using (private.is_admin()) with check (private.is_admin());

drop policy if exists "Admins insert activity logs" on public.activity_logs;
create policy "Admins insert activity logs" on public.activity_logs for insert to authenticated
with check (private.is_admin());
drop policy if exists "Admins read activity logs" on public.activity_logs;
create policy "Admins read activity logs" on public.activity_logs for select to authenticated
using (private.is_admin());

drop policy if exists "Admins manage WhatsApp messages" on public.whatsapp_messages;
create policy "Admins manage WhatsApp messages" on public.whatsapp_messages for all to authenticated
using (private.is_admin()) with check (private.is_admin());

drop policy if exists "Admins read inquiries" on public.property_inquiries;
create policy "Admins read inquiries" on public.property_inquiries for select to authenticated
using (private.is_admin());
drop policy if exists "Admins update inquiries" on public.property_inquiries;
create policy "Admins update inquiries" on public.property_inquiries for update to authenticated
using (private.is_admin()) with check (private.is_admin());
drop policy if exists "Admins delete inquiries" on public.property_inquiries;
create policy "Admins delete inquiries" on public.property_inquiries for delete to authenticated
using (private.is_admin());

drop policy if exists "Admins manage buyer requests" on public.buyer_requests;
create policy "Admins manage buyer requests" on public.buyer_requests for all to authenticated
using (private.is_admin()) with check (private.is_admin());
drop policy if exists "Public submit buyer requests" on public.buyer_requests;
create policy "Public submit buyer requests" on public.buyer_requests for insert to anon
with check (
  status = 'pending' and region = 'العقبة'
  and nullif(btrim(buyer_name), '') is not null
  and nullif(btrim(buyer_phone), '') is not null
);

grant insert (
  buyer_name, buyer_phone, buyer_email, property_type, transaction_type,
  region, neighborhood, budget_min_jod, budget_max_jod, area_min_sqm,
  area_max_sqm, details
) on public.buyer_requests to anon;
grant select, insert, update, delete on public.buyer_requests to authenticated;

create index if not exists buyer_requests_status_created_idx
on public.buyer_requests (status, created_at desc);
create index if not exists properties_status_published_idx
on public.properties (status, published_at desc);

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('property-images','property-images',false,8388608,array['image/jpeg','image/png','image/webp'])
on conflict (id) do update set public=false, file_size_limit=excluded.file_size_limit,
allowed_mime_types=excluded.allowed_mime_types;

drop policy if exists "Admins manage Aqaba property images" on storage.objects;
create policy "Admins manage Aqaba property images" on storage.objects for all to authenticated
using (bucket_id='property-images' and private.is_admin())
with check (bucket_id='property-images' and private.is_admin());

drop policy if exists "Public upload pending property images" on storage.objects;
create policy "Public upload pending property images" on storage.objects for insert to anon
with check (
  bucket_id='property-images'
  and (storage.foldername(name))[1]='incoming'
  and coalesce((storage.foldername(name))[2],'') ~ '^[0-9a-fA-F-]{36}$'
  and private.is_pending_property(((storage.foldername(name))[2])::uuid)
);

drop policy if exists "Public read approved property images" on storage.objects;
create policy "Public read approved property images" on storage.objects for select to anon
using (
  bucket_id='property-images'
  and (storage.foldername(name))[1]='incoming'
  and coalesce((storage.foldername(name))[2],'') ~ '^[0-9a-fA-F-]{36}$'
  and private.is_approved_property(((storage.foldername(name))[2])::uuid)
);

grant insert, select on storage.objects to anon;
