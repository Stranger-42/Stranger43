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
