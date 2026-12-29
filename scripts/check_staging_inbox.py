"""GitHub disposable socket test. Snapshot stays in memory."""
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from staging_inbox import package

project = os.environ["AQABA_LOCAL_E2E"]
if (os.environ.get("GITHUB_ACTIONS") != "true"
        or not re.fullmatch("aqaba-ci-[0-9]+-[0-9]+", project)
        or project != f"aqaba-ci-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"):
    raise SystemExit("Disposable CI only")


def run(sql, error=None):
    result = subprocess.run(
        ["docker", "exec", "-i", "supabase_db_" + project, "psql", "-XqAt",
         "-h", "/var/run/postgresql", "-U", "postgres", "-d", "postgres",
         "-v", "ON_ERROR_STOP=1"], input=sql, text=True, capture_output=True)
    if error:
        if not result.returncode or error not in result.stderr:
            raise RuntimeError("Expected rejection: " + error)
    elif result.returncode:
        raise RuntimeError(result.stderr.splitlines()[0])
    return result.stdout


sql = package().replace("@TARGET@", "inet_client_addr() is null")
run("begin; create table public.decoy(i int);\n" + sql, "Expected pristine")
run(sql)
run(sql, "Expected pristine")
print("PASS: staging clean install, drift and second installation denied")
rpc = """select public.store_whatsapp_intake(
 '[{"account_id":"1","phone_number_id":"2","message_id":"fixture","sender_id":"fixture",
    "kind":"text","timestamp":1,"text":"synthetic","media_id":""}]');"""
for role in ("anon", "authenticated"):
    for query in (rpc, "select * from public.whatsapp_messages"):
        run(f"set role {role};" + query, "permission denied")
    assert run(f"set role {role}; select count(*) from storage.objects;").strip() == "0"
print("PASS: staging denied client RPC and inbox, no visible objects")
service = "set role service_role;"
run(service + rpc.replace('"text","timestamp"', '"image","timestamp"').replace(
    '"media_id":""', '"media_id":"fixture"'), "violates check constraint")
assert run(service + rpc + rpc).splitlines() == ["1", "1"]
cols = """wa_message_id,sender_phone,message_text,media_metadata,raw_payload,processing_status,
source_account_id,source_phone_number_id,source_timestamp,source_kind,source_media_id,source_digest"""
export = f"copy public.whatsapp_messages ({cols}) to stdout;"
snapshot = run(export)
assert len(snapshot.splitlines()) == 1
# Only the synthetic inbox in this new runner. Exercise restore without disabling triggers.
run(f"""begin;
do $$begin
 if inet_client_addr() is not null or (select count(*) from public.whatsapp_messages) <> 1
 or not exists(select from public.whatsapp_messages where wa_message_id='fixture')
 then raise exception 'Not fixture'; end if;
end$$;
delete from public.whatsapp_messages where wa_message_id='fixture';
set local role service_role;
copy public.whatsapp_messages ({cols}) from stdin;
{snapshot}\\.
commit;""")
assert run(service + rpc).strip() == "1" and run(export) == snapshot
print("PASS: staging synthetic intake snapshot restored and replay deduplicated")

# Disposable role proof only. SET ROLE tests authorization, not login or TLS.
# All DDL and synthetic writes disappear together, including on psql failure.
proof = """
begin;
do $$begin
  if inet_client_addr() is not null or current_database()<>'postgres'
     or not exists(select from public.whatsapp_messages where wa_message_id='fixture')
  then raise exception 'Disposable socket required'; end if;
end$$;
create role ci_wa_writer nologin noinherit;
create role ci_wa_owner nologin noinherit;
grant ci_wa_owner, ci_wa_writer to postgres;
create schema ci_intake;
revoke all on schema ci_intake from public,anon,authenticated,service_role;
grant usage on schema ci_intake to ci_wa_writer;
grant usage,create on schema ci_intake to ci_wa_owner;
grant usage on schema public to ci_wa_owner;
create table private.ci_unrelated (payload text);
revoke all on private.ci_unrelated from public,ci_wa_writer,ci_wa_owner;
grant select (source_digest,wa_message_id), insert
  (wa_message_id,sender_phone,message_text,media_metadata,raw_payload,processing_status,
   source_account_id,source_phone_number_id,source_timestamp,source_kind,source_media_id,source_digest)
  on public.whatsapp_messages to ci_wa_owner;
create policy ci_insert on public.whatsapp_messages for insert to ci_wa_owner
  with check (source_kind='text');
create policy ci_digest on public.whatsapp_messages for select to ci_wa_owner
  using (source_kind='text');

-- Keep the actual trigger and RPC, substitute the effective definer identity only.
do $$declare src text;
begin
  src:=pg_get_functiondef('private.protect_whatsapp_source()'::regprocedure);
  if strpos(src,'current_user <> ''service_role''')=0 then raise exception 'Trigger drift'; end if;
  execute replace(src,'current_user <> ''service_role''','current_user <> ''ci_wa_owner''');
end$$;
alter function public.store_whatsapp_intake(jsonb) set schema ci_intake;
alter function ci_intake.store_whatsapp_intake(jsonb) security definer;
alter function ci_intake.store_whatsapp_intake(jsonb) set search_path=pg_catalog,pg_temp;
revoke all on function ci_intake.store_whatsapp_intake(jsonb)
  from public,anon,authenticated,service_role;
grant execute on function ci_intake.store_whatsapp_intake(jsonb) to ci_wa_writer;
alter function ci_intake.store_whatsapp_intake(jsonb) owner to ci_wa_owner;
revoke create on schema ci_intake from ci_wa_owner;

do $$declare r text;
begin
  foreach r in array array['ci_wa_writer','ci_wa_owner'] loop
    if exists(select from pg_roles where rolname=r and
        (rolsuper or rolcanlogin or rolcreaterole or rolcreatedb or rolbypassrls or rolreplication))
       or exists(select from pg_auth_members where member=to_regrole(r))
       or has_column_privilege(r,'public.whatsapp_messages','message_text','select')
       or has_schema_privilege(r,'ci_intake','create')
    then raise exception 'Excess role privileges'; end if;
  end loop;
  foreach r in array array['anon','authenticated','service_role'] loop
    if has_function_privilege(r,'ci_intake.store_whatsapp_intake(jsonb)','execute')
       or has_schema_privilege(r,'ci_intake','usage')
       or pg_has_role(r,'ci_wa_writer','member') or pg_has_role(r,'ci_wa_owner','member')
    then raise exception 'Unexpected caller'; end if;
  end loop;
end$$;

set local role ci_wa_writer;
do $$declare q text; msg jsonb := $batch$@BATCH@$batch$;
begin
  if current_user<>'ci_wa_writer' or
     has_any_column_privilege(current_user,'public.whatsapp_messages','select,insert,update,references')
     or has_table_privilege(current_user,'public.whatsapp_messages','delete,truncate,trigger')
  then raise exception 'Direct grant'; end if;
  foreach q in array array[
    'select source_digest from public.whatsapp_messages',
    'insert into public.whatsapp_messages default values',
    'update public.whatsapp_messages set message_text=null',
    'delete from public.whatsapp_messages',
    'select * from private.ci_unrelated',
    'update private.ci_unrelated set payload=null',
    'delete from private.ci_unrelated'
  ] loop
    begin
      execute q;
      raise exception 'Direct access unexpectedly allowed';
    exception when insufficient_privilege then null;
    end;
  end loop;
  if ci_intake.store_whatsapp_intake(msg) is distinct from 1 then raise exception 'Insert'; end if;
  if ci_intake.store_whatsapp_intake(msg) is distinct from 1 then raise exception 'Replay'; end if;
  begin
    perform ci_intake.store_whatsapp_intake(jsonb_set(msg,'{0,text}',to_jsonb('changed'::text)));
    raise exception 'Conflict accepted';
  exception when unique_violation then null;
  end;
end$$;
reset role;
do $$begin
  if (select count(*) from public.whatsapp_messages where wa_message_id='writer-proof')<>1
  then raise exception 'Duplicate or missing proof'; end if;
end$$;
rollback;
"""
batch = rpc.split("'")[1].replace("fixture", "writer-proof")
run(proof.replace("@BATCH@", batch))
assert run(export) == snapshot
print("PASS: dedicated writer RPC only, denied direct access and membership, replay, conflict and rollback")
