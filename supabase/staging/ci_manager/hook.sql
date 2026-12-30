-- CI only, installed before synthetic signup. No metadata-based promotion.
begin;
do $$begin
 if (@TARGET@) is not true or exists(select from auth.users)
 then raise exception 'not empty'; end if;
end$$;
create schema lab_bind;
revoke all on schema lab_bind from public,anon,authenticated,service_role;
create table lab_bind.manager(uid uuid primary key references auth.users(id));
revoke all on lab_bind.manager from public,anon,authenticated,service_role;
grant usage on schema lab_bind to supabase_auth_admin;
grant select(uid) on lab_bind.manager to supabase_auth_admin;
create function lab_bind.issue(event jsonb) returns jsonb
language sql stable security invoker set search_path=pg_catalog,pg_temp as $$
 select case when event->'claims'->>'role'='authenticated'
 and event->'claims'->>'sub'=event->>'user_id'
 and event->'claims'->>'is_anonymous'='false'
 and exists(select from lab_bind.manager where uid=(event->>'user_id')::uuid)
 then jsonb_set(event,'{claims,role}','"lab_manager"') else event end
$$;
revoke all on function lab_bind.issue(jsonb) from public,anon,authenticated,service_role;
grant execute on function lab_bind.issue(jsonb) to supabase_auth_admin;
commit;
