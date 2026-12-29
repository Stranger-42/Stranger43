-- REVIEW DRAFT ONLY: apply to an isolated test database first.
-- Requires the existing public.whatsapp_messages table and its unique
-- wa_message_id constraint. Never apply automatically to a remote database.
begin;

alter table public.whatsapp_messages
  add column source_account_id text,
  add column source_phone_number_id text,
  add column source_timestamp bigint,
  add column source_kind text,
  add column source_media_id text,
  add column source_digest bytea;

-- Legacy rows keep NULL source fields. New provider rows must be complete.
alter table public.whatsapp_messages add constraint whatsapp_source_complete check (
  (source_account_id is null and source_phone_number_id is null
   and source_timestamp is null and source_kind is null
   and source_media_id is null and source_digest is null)
  or
  (source_account_id is not null and source_account_id ~ '^[0-9]{1,128}$'
   and source_phone_number_id is not null and source_phone_number_id ~ '^[0-9]{1,128}$'
   and source_timestamp is not null and source_timestamp between 0 and 999999999999
   and source_kind is not null and source_kind in ('text','image','audio')
   and source_digest is not null and octet_length(source_digest)=32
   and wa_message_id is not null
   and ((source_kind='text' and source_media_id is null)
        or (source_kind in ('image','audio') and source_media_id is not null)))
);

-- The existing global WA message ID uniqueness is deliberately retained.
-- A cross-account collision is rejected (not treated as the same delivery).
-- This additional unique index documents the intended provider scope.
create unique index whatsapp_source_identity_idx
  on public.whatsapp_messages(source_account_id,source_phone_number_id,wa_message_id)
  where source_account_id is not null;

alter table public.whatsapp_messages enable row level security;

-- Preserve original incoming data while allowing review/processing status,
-- processing error, property/broker association and processed time updates.
create function private.protect_whatsapp_source() returns trigger
language plpgsql security invoker set search_path = pg_catalog
as $$
begin
  if tg_op = 'INSERT' then
    if new.source_account_id is not null and current_user <> 'service_role' then
      raise exception 'Only server intake can create source records' using errcode='42501';
    end if;
    return new;
  end if;
  if old.source_account_id is null and new.source_account_id is not null then
    raise exception 'Existing records cannot become incoming provider records' using errcode='23514';
  end if;
  if old.source_account_id is not null and
     row(new.wa_message_id,new.sender_phone,new.message_text,new.media_metadata,new.raw_payload,
         new.source_account_id,new.source_phone_number_id,new.source_timestamp,
         new.source_kind,new.source_media_id,new.source_digest) is distinct from
     row(old.wa_message_id,old.sender_phone,old.message_text,old.media_metadata,old.raw_payload,
         old.source_account_id,old.source_phone_number_id,old.source_timestamp,
         old.source_kind,old.source_media_id,old.source_digest)
  then
    raise exception 'Original incoming message is immutable' using errcode='23514';
  end if;
  return new;
end;
$$;
revoke all on function private.protect_whatsapp_source() from public, anon, authenticated;
create trigger whatsapp_source_immutable before insert or update on public.whatsapp_messages
  for each row execute function private.protect_whatsapp_source();

-- Server-only RPC. SECURITY INVOKER: no privilege elevation; no publication
-- or outbound calls. Each call is one transaction in PostgREST.
create function public.store_whatsapp_intake(p_messages jsonb) returns integer
language plpgsql security invoker set search_path = pg_catalog
as $$
declare
  item jsonb;
  key_names constant text[] := array[
    'account_id','phone_number_id','message_id','sender_id','kind','timestamp','text','media_id'
  ];
  provider_account text;
  provider_phone text;
  provider_id text;
  sender text;
  msg_kind text;
  msg_epoch bigint;
  msg_text text;
  media text;
  fingerprint bytea;
  existing bytea;
  changed integer;
  accepted integer := 0;
begin
  if jsonb_typeof(p_messages) is distinct from 'array' then
    raise exception 'Invalid intake batch' using errcode='22023';
  end if;
  if jsonb_array_length(p_messages) not between 1 and 1000
     or octet_length(p_messages::text)>8388608 then
    raise exception 'Invalid intake batch size' using errcode='22023';
  end if;

  for item in select value from jsonb_array_elements(p_messages) loop
    if jsonb_typeof(item) is distinct from 'object' then
      raise exception 'Invalid intake record' using errcode='22023';
    end if;
    if not (item ?& key_names) or (item - key_names) <> '{}'::jsonb
       or jsonb_typeof(item->'account_id') is distinct from 'string'
       or jsonb_typeof(item->'phone_number_id') is distinct from 'string'
       or jsonb_typeof(item->'message_id') is distinct from 'string'
       or jsonb_typeof(item->'sender_id') is distinct from 'string'
       or jsonb_typeof(item->'kind') is distinct from 'string'
       or jsonb_typeof(item->'timestamp') is distinct from 'number'
       or jsonb_typeof(item->'text') is distinct from 'string'
       or jsonb_typeof(item->'media_id') is distinct from 'string'
    then
      raise exception 'Invalid intake fields' using errcode='22023';
    end if;
    provider_account:=item->>'account_id';
    provider_phone:=item->>'phone_number_id';
    provider_id:=item->>'message_id';
    sender:=item->>'sender_id';
    msg_kind:=item->>'kind';
    msg_text:=item->>'text';
    media:=item->>'media_id';

    if provider_account !~ '^[0-9]{1,128}$' or provider_phone !~ '^[0-9]{1,128}$'
       or char_length(provider_id) not between 1 and 512 or provider_id !~ '^[-A-Za-z0-9_.:=+]+$'
       or char_length(sender) not between 1 and 512 or sender !~ '^[-A-Za-z0-9_.:=+]+$'
       or msg_kind not in ('text','image','audio')
       or (item->>'timestamp') !~ '^[0-9]{1,12}$'
       or char_length(msg_text)>4096
       or (msg_kind='text' and media<>'')
       or (msg_kind in ('image','audio') and (char_length(media) not between 1 and 512 or media !~ '^[-A-Za-z0-9_.:=+]+$'))
    then
      raise exception 'Invalid intake values' using errcode='22023';
    end if;
    msg_epoch:=(item->>'timestamp')::bigint;
    fingerprint:=sha256(convert_to(item::text,'UTF8'));

    insert into public.whatsapp_messages
      (wa_message_id,sender_phone,message_text,media_metadata,raw_payload,processing_status,
       source_account_id,source_phone_number_id,source_timestamp,source_kind,source_media_id,source_digest)
    values (provider_id,sender,msg_text,
       case when msg_kind='text' then '[]'::jsonb
            else jsonb_build_array(jsonb_build_object('type',msg_kind,'id',media)) end,
       null,'received',provider_account,provider_phone,msg_epoch,msg_kind,nullif(media,''),fingerprint)
    -- Arbitrate both the global key and scoped unique index during races.
    -- A skipped insert still requires an exact fingerprint below.
    on conflict do nothing;
    get diagnostics changed = row_count;

    if changed=0 then
      select source_digest into existing from public.whatsapp_messages
        where wa_message_id=provider_id;
      if not found or existing is distinct from fingerprint then
        -- Never overwrite a record or acknowledge a conflicting replay.
        -- The exception rolls back earlier inserts in this same RPC.
        raise exception 'Conflicting incoming message' using errcode='23505';
      end if;
    end if;
    accepted:=accepted+1;
  end loop;
  return accepted;
end;
$$;

revoke all on function public.store_whatsapp_intake(jsonb) from public, anon, authenticated;
grant execute on function public.store_whatsapp_intake(jsonb) to service_role;
-- Existing service_role table grants are required; do not broaden them here.
commit;
