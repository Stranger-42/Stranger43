-- Local CI only. Consent creates a private link, never publication approval.
begin;
do $$begin
 if (@TARGET@) is not true
 or not exists(select from aq_gate.allowed)
 or exists(select from aq_gate.allowed where uid='@MANAGER@')
 then raise exception 'fixture mismatch'; end if;
end$$;
create role lab_manager nologin noinherit;
create role lab_bridge nologin noinherit;
grant lab_manager to authenticator;
grant lab_bridge to postgres;
insert into lab_bind.manager values ('@MANAGER@');
grant usage on schema lab_bind to lab_bridge;
grant select(uid) on lab_bind.manager to lab_bridge;
create schema lab_review;
revoke all on schema lab_review from public,anon,authenticated,service_role;
grant usage on schema lab_review to lab_manager;
grant usage,create on schema lab_review to lab_bridge;
grant usage on schema private to lab_bridge;
grant select(id,source_kind,processing_status,source_account_id,source_phone_number_id)
 on private.whatsapp_messages to lab_bridge;
create policy lab_read on private.whatsapp_messages for select to lab_bridge
 using(source_kind='text' and processing_status='received'
 and source_account_id='123456' and source_phone_number_id='987654');
create table private.lab_pending(
 draft uuid primary key default gen_random_uuid(),
 source uuid unique not null references private.whatsapp_messages(id),
 status text not null default 'pending' check(status='pending'),
 consent_by uuid not null, consent_at timestamptz not null default now());
revoke all on private.lab_pending from public,anon,authenticated,service_role;
alter table private.lab_pending enable row level security;
alter table private.lab_pending force row level security;
grant insert(source,consent_by),select(source,draft,status) on private.lab_pending to lab_bridge;
create policy lab_insert on private.lab_pending for insert to lab_bridge
 with check(consent_by='@MANAGER@' and status='pending');
create policy lab_state on private.lab_pending for select to lab_bridge using(true);
create function lab_review.review_text(p_source uuid default null,p_consent boolean default false)
 returns table(source_id uuid,state text,draft_id uuid)
 language plpgsql security definer set search_path=pg_catalog,pg_temp as $$
declare c jsonb:=current_setting('request.jwt.claims',true)::jsonb;
begin
 if session_user <> 'authenticator' or current_setting('role') <> 'lab_manager'
 or (c @> '{"sub":"@MANAGER@","role":"lab_manager","aud":"authenticated","iss":"@ISSUER@","is_anonymous":false}') is not true
 or not exists(select from lab_bind.manager where uid=(c->>'sub')::uuid)
 then raise insufficient_privilege; end if;
 if p_source is not null then
  if p_consent is not true then raise insufficient_privilege; end if;
  insert into private.lab_pending(source,consent_by)
   select m.id,(c->>'sub')::uuid from private.whatsapp_messages m where m.id=p_source
   on conflict(source) do nothing;
 end if;
 return query select m.id,coalesce(d.status,'received'),d.draft
 from private.whatsapp_messages m left join private.lab_pending d on d.source=m.id
 where p_source is null or m.id=p_source order by m.id limit 25;
end$$;
alter function lab_review.review_text(uuid,boolean) owner to lab_bridge;
revoke create on schema lab_review from lab_bridge;
revoke all on function lab_review.review_text(uuid,boolean) from public,anon,authenticated,service_role;
grant execute on function lab_review.review_text(uuid,boolean) to lab_manager;
revoke lab_bridge from postgres;
commit;

