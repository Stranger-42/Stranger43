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
  request_id uuid not null unique default gen_random_uuid(),
  cancelled boolean not null default false,
  lease uuid, deadline timestamptz,
  attempts integer not null default 0 check(attempts between 0 and 3),
  settling boolean not null default false,
  output_digest text check(output_digest ~ '^[a-f0-9]{64}$'),
  check ((lease is null) = (deadline is null)),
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
    select m.id, coalesce(c.revision=p_expected and not c.cancelled,false)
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
      selected_at=now(),revision=excluded.revision,output_path=excluded.output_path,
          request_id=excluded.request_id,cancelled=false,lease=null,deadline=null,
          attempts=0,settling=false,output_digest=null
      where c.verified_object is null and (c.cancelled or c.revision<>excluded.revision);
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

-- Invalidation is permanent even if an administrator is later reactivated.
create function private.invalidate_image_reviewer() returns trigger
language plpgsql security definer set search_path='' as $$
begin
  if tg_op='DELETE' or not new.active or new.user_id<>old.user_id then
    update private.wa_image_choices set cancelled=true,lease=null,deadline=null
      where reviewer=old.user_id and verified_object is null;
  end if;
  return null;
end $$;
revoke all on function private.invalidate_image_reviewer() from public,anon,authenticated,service_role;
create trigger cancel_image_reviewer after update or delete on public.admin_users
for each row execute function private.invalidate_image_reviewer();

create function public.cancel_wa_review_image(p_listing uuid,p_message uuid,p_expected timestamptz)
returns boolean language plpgsql security definer set search_path='' as $$
begin
  if auth.uid() is null or private.is_admin() is not true or not exists(
    select 1 from public.admin_users where user_id=auth.uid() and active for share
  ) then raise exception 'Denied' using errcode='42501'; end if;
  perform 1 from public.properties where id=p_listing and status='pending'
    and updated_at=p_expected for update;
  if not found then return false; end if;
  update private.wa_image_choices set cancelled=true,lease=null,deadline=null
    where listing=p_listing and message=p_message and revision=p_expected
      and not cancelled and verified_object is null;
  if not found then return false; end if;
  -- Fence delayed UI clicks for the cancelled revision.
  update public.properties set updated_at=clock_timestamp() where id=p_listing;
  return true;
end $$;
revoke all on function public.cancel_wa_review_image(uuid,uuid,timestamptz)
  from public,anon,authenticated,service_role;
grant execute on function public.cancel_wa_review_image(uuid,uuid,timestamptz) to authenticated;

-- CI socket only, invoker rights. No exposed worker RPC or new storage grants.
create function private.image_step(rid uuid, action text, token uuid default null,
  digest_in text default null, object_in uuid default null) returns jsonb
language plpgsql security invoker set search_path='' as $$
declare
  c private.wa_image_choices%rowtype;
  j private.wa_media_jobs%rowtype;
  rev timestamptz;
  obj uuid;
  active_manager boolean;
begin
  if inet_client_addr() is not null or current_user<>'postgres' then
    raise exception 'Isolated worker only' using errcode='42501';
  end if;
  select * into c from private.wa_image_choices where request_id=rid;
  if not found then return '{"state":"cancelled"}'; end if;
  perform 1 from public.admin_users where user_id=c.reviewer and active for share;
  active_manager:=found;
  select updated_at into rev from public.properties where id=c.listing and status='pending' for update;
  select * into c from private.wa_image_choices where request_id=rid for update;
  if not found then return '{"state":"cancelled"}'; end if;
  if c.verified_object is not null then return '{"state":"complete"}'; end if;
  if c.cancelled or not active_manager or rev is distinct from c.revision then
    return '{"state":"cancelled"}';
  end if;
  select w.* into j from private.wa_media_jobs w
    join public.whatsapp_messages m on (w.account,w.phone,w.sender,w.media,w.kind)=
      (m.source_account_id,m.source_phone_number_id,m.sender_phone,m.source_media_id,m.source_kind)
    join private.whatsapp_draft_links l on l.message_id=m.id and l.property_id=m.property_id
    join storage.objects o on o.bucket_id='wa-private-media' and o.name=w.object_key
    where w.id=c.job and w.state='complete' and w.kind='image' and w.mime in ('image/png','image/jpeg')
      and l.message_id=c.message and l.property_id=c.listing
    for share of w,m,l,o;
  if not found then return '{"state":"cancelled"}'; end if;
  select id into obj from storage.objects where name=c.output_path and bucket_id='property-images'
    for share;
  if action='claim' then
    if c.deadline>clock_timestamp() then return '{"state":"busy"}'; end if;
    if c.attempts=3 and (c.settling or c.output_digest is null or obj is null) then
      return '{"state":"exhausted"}';
    end if;
    update private.wa_image_choices set lease=gen_random_uuid(),deadline=clock_timestamp()+interval '2 minutes',
      settling=(attempts=3), attempts=least(3,attempts+1) where request_id=rid returning * into c;
    return jsonb_build_object('state','working','lease',c.lease,'source',j.object_key,
      'sha',j.digest,'mime',j.mime,'listing',c.listing,'path',c.output_path,
      'expected',c.output_digest,'object',obj,'settling',c.settling);
  end if;
  if c.lease is null or c.lease is distinct from token or c.deadline<=clock_timestamp() then
    return '{"state":"stale"}';
  end if;
  if action='fail' then
    update private.wa_image_choices set lease=null,deadline=null where request_id=rid;
    return '{"state":"retry"}';
  elsif action='prepare' and not c.settling and obj is null
      and digest_in ~ '^[a-f0-9]{64}$' and (c.output_digest is null or c.output_digest=digest_in) then
    update private.wa_image_choices set output_digest=digest_in where request_id=rid;
    return '{"state":"prepared"}';
  elsif action='inspect' and obj is not null and c.output_digest=digest_in then
    return jsonb_build_object('state','inspect','object',obj);
  elsif action='finish' and obj=object_in and c.output_digest=digest_in then
    update private.wa_image_choices set verified_object=obj,lease=null,deadline=null where request_id=rid;
    insert into public.property_images(property_id,bucket_id,object_path,is_cover)
      values(c.listing,'property-images',c.output_path,
             not exists(select 1 from public.property_images where property_id=c.listing));
    return '{"state":"complete"}';
  end if;
  return '{"state":"blocked"}';
end $$;
revoke all on function private.image_step(uuid,text,uuid,text,uuid)
  from public,anon,authenticated,service_role;
commit;
