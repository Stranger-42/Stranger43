-- Disposable Supabase CI only. No production migration.
begin;
do $$
begin
  if current_setting('aqaba.isolated_ci',true) is distinct from 'yes'
     or inet_client_addr() is not null
     or to_regclass('public.publication_jobs') is null then
    raise exception 'Requires isolated replay' using errcode='42501';
  end if;
end $$;

insert into storage.buckets(id,name,public,file_size_limit,allowed_mime_types)
values ('wa-private-media','wa-private-media',false,16777216,array['image/png','image/jpeg','audio/ogg']);
-- Restrict even if another permissive policy is added later.
create policy wa_private_media_only on storage.objects as restrictive for all to anon, authenticated
using (bucket_id <> 'wa-private-media') with check (bucket_id <> 'wa-private-media');

create table private.wa_media_jobs (
  id uuid primary key default gen_random_uuid(),
  original_id uuid not null references public.whatsapp_messages(id) on delete restrict,
  account text not null, phone text not null, sender text not null, media text not null,
  kind text not null check(kind in ('image','audio')),
  unique(account,phone,sender,media),
  state text not null default 'pending' check(state in ('pending','working','failed','complete')),
  attempts int not null default 0 check(attempts between 0 and 3),
  lease uuid, deadline timestamptz,
  settling boolean not null default false,
  transcript text check(kind='audio' and length(btrim(transcript)) between 1 and 4096 or transcript is null),
  mime text check((kind='image' and mime in ('image/jpeg','image/png')) or (kind='audio' and mime='audio/ogg')),
  digest text check(digest ~ '^[a-f0-9]{64}$'),
  object_key text generated always as ('v1/' || id::text || '/' || digest) stored,
  check ((state='working') = (lease is not null and deadline is not null)),
  check (state <> 'complete' or digest is not null)
);
alter table private.wa_media_jobs enable row level security;
revoke all on private.wa_media_jobs from public, anon, authenticated, service_role;

-- Only this routine mutates jobs. Identity comes from the immutable inbox,
-- never from the worker. A lost lease cannot complete a newer attempt.
create function public.wa_media_step(p_message uuid, p_action text,
  p_lease uuid default null, p_digest text default null, p_mime text default null, p_transcript text default null)
returns jsonb language plpgsql security definer set search_path='' as $$
declare
  m public.whatsapp_messages%rowtype;
  j private.wa_media_jobs%rowtype;
begin
  if not exists(select 1 from storage.buckets where id='wa-private-media' and public is false) then
    raise exception 'Private storage unavailable';
  end if;
  select * into strict m from public.whatsapp_messages where id=p_message
    and source_kind in ('image','audio') and source_media_id is not null;
  if p_action='claim' then
    insert into private.wa_media_jobs(original_id,account,phone,sender,media,kind)
    values (m.id,m.source_account_id,m.source_phone_number_id,m.sender_phone,m.source_media_id,m.source_kind)
    on conflict(account,phone,sender,media) do nothing;
  end if;
  select * into strict j from private.wa_media_jobs
    where (account,phone,sender,media)=(m.source_account_id,m.source_phone_number_id,m.sender_phone,m.source_media_id)
    for update;
  if j.kind<>m.source_kind then raise exception 'Conflicting kind'; end if;
  if p_action='claim' then
    if j.state='complete' then return '{"status":"duplicate"}'; end if;
    if j.state='working' and j.deadline>clock_timestamp() then return '{"status":"busy"}'; end if;
    if j.attempts=3 and not j.settling and j.digest is not null and exists (
      select 1 from storage.objects where bucket_id='wa-private-media' and name=j.object_key
    ) then
      -- One verification lease only. Never authorize another prepare or upload.
      update private.wa_media_jobs set settling=true,state='working',
        lease=gen_random_uuid(),deadline=clock_timestamp()+interval '5 minutes'
        where id=j.id returning * into j;
    elsif j.attempts>=3 then
      update private.wa_media_jobs set state='failed',lease=null,deadline=null where id=j.id;
      return '{"status":"failed"}';
    else
      update private.wa_media_jobs set attempts=attempts+1,state='working',
      lease=gen_random_uuid(),deadline=clock_timestamp()+interval '5 minutes'
      where id=j.id returning * into j;
    end if;
  elsif j.state<>'working' or j.lease is distinct from p_lease or j.deadline<=clock_timestamp() then
    raise exception 'Invalid lease';
  elsif p_action='prepare' and not j.settling and p_digest is not null and p_mime is not null then
    if (j.kind='audio') <> (p_transcript is not null) and j.transcript is null then
      raise exception 'Invalid transcript';
    end if;
    if j.digest is not null and (j.mime<>p_mime or p_transcript is not null) then
      raise exception 'Prepared metadata is immutable';
    end if;
    if j.digest is not null and j.digest<>p_digest then raise exception 'Content changed'; end if;
    update private.wa_media_jobs set digest=p_digest,mime=p_mime,transcript=coalesce(transcript,p_transcript) where id=j.id returning * into j;
  elsif p_action='fail' then
    update private.wa_media_jobs set state=case when attempts>=3 and (digest is null or settling) then 'failed' else 'pending' end,
      lease=null,deadline=null where id=j.id returning * into j;
  elsif p_action='complete' and j.digest=p_digest and exists (
    select 1 from storage.objects where bucket_id='wa-private-media' and name=j.object_key
  ) then
    update private.wa_media_jobs set state='complete',lease=null,deadline=null where id=j.id returning * into j;
  else
    raise exception 'Invalid transition or missing object';
  end if;
  return jsonb_build_object('status',j.state,'lease',j.lease,'key',j.object_key,'sha256',j.digest,'attempt',j.attempts,
    'settling',j.settling,'mime',j.mime,'kind',j.kind,'account',j.account,'phone',j.phone,
    'sender',j.sender,'media',j.media,'transcribed',j.transcript is not null);
end $$;
revoke all on function public.wa_media_step(uuid,text,uuid,text,text,text) from public,anon,authenticated;
grant execute on function public.wa_media_step(uuid,text,uuid,text,text,text) to service_role;

-- Read-only snapshot: ordered audio transcripts only. Reject the entire
-- selection on ambiguity and never return a job, a storage key or an identity.
create function public.preview_wa_audio(p_messages uuid[], p_confirmed boolean)
returns jsonb language plpgsql stable security definer set search_path='' as $$
declare
  n int := cardinality(p_messages);
  valid_count int;
  scopes int;
  media_count int;
  unique_media int;
  lines jsonb;
begin
  if auth.uid() is null or private.is_admin() is not true
     or not exists(select 1 from public.admin_users where user_id=auth.uid() and active is true) then
    raise exception 'Manager required' using errcode='42501';
  end if;
  if p_confirmed is not true or n is null or n not between 1 and 20
     or array_ndims(p_messages)<>1 or n<>(select count(distinct x) from unnest(p_messages) x) then
    raise exception 'Invalid selection' using errcode='22023';
  end if;
  select count(*), count(distinct (m.source_account_id,m.source_phone_number_id,m.sender_phone)),
         count(j.id), count(distinct j.id),
         coalesce(jsonb_agg(j.transcript order by pick.ord) filter(where m.source_kind='audio'),'[]'::jsonb)
    into valid_count,scopes,media_count,unique_media,lines
    from unnest(p_messages) with ordinality pick(mid,ord)
    join public.whatsapp_messages m on m.id=pick.mid
    left join private.wa_media_jobs j on
      (j.account,j.phone,j.sender,j.media,j.kind)=
      (m.source_account_id,m.source_phone_number_id,m.sender_phone,m.source_media_id,m.source_kind)
    where m.source_account_id is not null and m.source_phone_number_id is not null
      and nullif(btrim(m.sender_phone),'') is not null
      and m.property_id is null and m.processing_status in ('received','processing','failed')
      and not exists (select 1 from private.whatsapp_draft_links l where l.message_id=m.id)
      and (m.source_kind='text' or (j.state='complete'
           and (m.source_kind='image' or (m.source_kind='audio' and j.transcript is not null))));
  if valid_count<>n or scopes<>1 or media_count<>unique_media then
    raise exception 'Invalid selection' using errcode='22023';
  end if;
  return lines;
end $$;
revoke all on function public.preview_wa_audio(uuid[],boolean) from public,anon,service_role;
grant execute on function public.preview_wa_audio(uuid[],boolean) to authenticated;
commit;
