-- Disposable CI database only. Minimal replica of relevant production schema.
-- This fixture's admin flag is deliberately synthetic; not real Supabase Auth.
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
create schema private;
revoke all on schema private from public;
grant usage on schema private to authenticated, service_role;
create function private.is_admin() returns boolean language sql stable
as $$ select coalesce(current_setting('aqaba.test_admin',true),'false')='true' $$;
revoke all on function private.is_admin() from public;
grant execute on function private.is_admin() to authenticated;
create table public.whatsapp_messages (
  id uuid primary key default gen_random_uuid(),
  wa_message_id text unique, sender_phone text not null, message_text text,
  media_metadata jsonb not null default '[]'::jsonb, raw_payload jsonb,
  processing_status text not null default 'received' check (processing_status in ('received','processing','processed','failed','ignored')),
  processing_error text, broker_id uuid, property_id uuid,
  received_at timestamptz not null default now(), processed_at timestamptz
);
alter table public.whatsapp_messages enable row level security;
revoke all on table public.whatsapp_messages from public, anon, authenticated;
grant select,insert,update,delete on table public.whatsapp_messages to authenticated, service_role;
create policy "Admins manage WhatsApp messages" on public.whatsapp_messages
  for all to authenticated using (private.is_admin()) with check (private.is_admin());
insert into public.whatsapp_messages(wa_message_id,sender_phone,message_text)
values ('legacy.synthetic','synthetic-test','legacy row');
