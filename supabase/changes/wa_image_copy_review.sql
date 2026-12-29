-- Disposable CI only. No production worker grants.
begin;
do $$ begin
  if current_setting('aqaba.isolated_ci',true) is distinct from 'yes'
     or inet_client_addr() is not null then raise exception 'Isolated CI required'; end if;
end $$;

create table private.wa_image_choices (
  listing uuid references public.properties on delete cascade,
  message uuid references private.whatsapp_draft_links(message_id),
  job uuid not null references private.wa_media_jobs,
  reviewer uuid not null,
  selected_at timestamptz not null default now(),
  revision timestamptz not null,
  output_path text not null unique,
  verified_object uuid,
  primary key(listing,message)
);
alter table private.wa_image_choices enable row level security;
revoke all on private.wa_image_choices from public,anon,authenticated,service_role;

-- Return only internal message UUIDs and request state for this pending revision.
create function public.list_wa_review_images(p_listing uuid,p_expected timestamptz)
returns table(message_id uuid, requested boolean)
language plpgsql stable security definer set search_path='' as $$
begin
  if auth.uid() is null or private.is_admin() is not true
     or not exists(select 1 from public.admin_users where user_id=auth.uid() and active)
  then raise exception 'Selection denied' using errcode='42501'; end if;
  return query
    select m.id, coalesce(c.revision=p_expected,false)
    from public.properties p
    join private.whatsapp_draft_links l on l.property_id=p.id
    join public.whatsapp_messages m on m.id=l.message_id and m.property_id=p.id
    join private.wa_media_jobs w on (w.account,w.phone,w.sender,w.media,w.kind)=
      (m.source_account_id,m.source_phone_number_id,m.sender_phone,m.source_media_id,m.source_kind)
    join storage.objects o on o.bucket_id='wa-private-media' and o.name=w.object_key
    left join private.wa_image_choices c on c.listing=p.id and c.message=m.id
    where p.id=p_listing and p.status='pending' and p.updated_at=p_expected
      and w.kind='image' and w.state='complete' and w.mime in ('image/png','image/jpeg')
      and c.verified_object is null
    order by m.id limit 20;
end $$;
revoke all on function public.list_wa_review_images(uuid,timestamptz)
  from public,anon,authenticated,service_role;
grant execute on function public.list_wa_review_images(uuid,timestamptz) to authenticated;

create function public.select_wa_review_image(p_listing uuid,p_message uuid,
  p_expected timestamptz,p_confirm boolean) returns boolean
language plpgsql security definer set search_path='' as $$
declare j private.wa_media_jobs%rowtype;
begin
  if auth.uid() is null or private.is_admin() is not true or p_confirm is not true
     or not exists(select 1 from public.admin_users where user_id=auth.uid() and active for share)
  then raise exception 'Selection denied' using errcode='42501'; end if;
  perform 1 from public.properties where id=p_listing and status='pending'
    and updated_at=p_expected for update;
  if not found then return false; end if;
  select w.* into j from private.whatsapp_draft_links l
    join public.whatsapp_messages m on m.id=l.message_id and m.property_id=l.property_id
    join private.wa_media_jobs w on (w.account,w.phone,w.sender,w.media,w.kind)=
      (m.source_account_id,m.source_phone_number_id,m.sender_phone,m.source_media_id,m.source_kind)
    where l.property_id=p_listing and l.message_id=p_message and w.kind='image'
      and exists(select 1 from storage.objects o where o.bucket_id='wa-private-media' and o.name=w.object_key)
      and w.state='complete' and w.mime in ('image/png','image/jpeg');
  if not found then return false; end if;
  insert into private.wa_image_choices as c(listing,message,job,reviewer,revision,output_path)
    values(p_listing,p_message,j.id,auth.uid(),p_expected,
      'incoming/'||p_listing::text||'/'||replace(gen_random_uuid()::text,'-','')||
      case when j.mime='image/png' then '.png' else '.jpg' end)
    on conflict(listing,message) do update set reviewer=excluded.reviewer,
      selected_at=now(),revision=excluded.revision,output_path=excluded.output_path
      where c.verified_object is null and c.revision<>excluded.revision;
  return found;
end $$;
revoke all on function public.select_wa_review_image(uuid,uuid,timestamptz,boolean)
  from public,anon,authenticated,service_role;
grant execute on function public.select_wa_review_image(uuid,uuid,timestamptz,boolean) to authenticated;

-- Runs before guard_listing_image touches the pending revision. Only the isolated
-- worker transaction can record the UUID of a verified, re-read output object.
create function private.check_wa_copy() returns trigger
language plpgsql security definer set search_path='' as $$
declare rev timestamptz;
begin
  select updated_at into rev from public.properties where id=new.property_id
    and status='pending' for update;
  if exists(select 1 from private.whatsapp_draft_links where property_id=new.property_id)
     and not exists(
       select 1 from private.wa_image_choices c
       join public.admin_users a on a.user_id=c.reviewer and a.active
       join storage.objects o on o.id=c.verified_object and o.name=c.output_path
       where c.listing=new.property_id and c.revision=rev and o.bucket_id='property-images'
         and new.bucket_id=o.bucket_id and new.object_path=c.output_path)
  then raise exception 'Verified copy required' using errcode='42501'; end if;
  return new;
end $$;
revoke all on function private.check_wa_copy() from public,anon,authenticated,service_role;
create trigger check_wa_copy before insert on public.property_images
for each row execute function private.check_wa_copy();
commit;
