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


def check_review():
    template = (Path(__file__).resolve().parents[1] /
                "supabase/staging/text_review.sql.in").read_text()
    assert template.endswith("commit;\n") and template.count("commit;") == 1
    draft = template.removesuffix("commit;\n").replace(
        "@TARGET@", "inet_client_addr() is null").replace(
        "@ACCOUNT@", "123456").replace("@PHONE@", "987654")
    run(draft.replace("inet_client_addr() is null", "false"), "Wrong or busy target")
    run(draft.replace("987654", "bad"), "Invalid source")
    run("begin; create table public.decoy(i int);\n" + draft, "Expected pristine")
    run(draft + draft, "Expected pristine")
    # CI postgres alone may assume the locked role in this rolled-back transaction.
    checks = """
grant aq_text_writer to postgres;
set local role aq_text_writer;
do $test$
declare
  m jsonb := '{"account_id":"123456","phone_number_id":"987654","message_id":"a",
    "sender_id":"synthetic","kind":"text","timestamp":1,"text":"sample","media_id":""}';
  bad jsonb;
  q text;
begin
  foreach q in array array['select * from private.whatsapp_messages',
    'insert into private.whatsapp_messages default values',
    'update private.whatsapp_messages set message_text=null',
    'delete from private.whatsapp_messages',
    'create table aq_intake.unwanted(i int)'] loop
    begin
      execute q;
      raise exception 'Privilege leak';
    exception when insufficient_privilege then null; end;
  end loop;
  for i in 1..2 loop
    if aq_intake.store_whatsapp_intake(jsonb_build_array(m)) is distinct from 1
      then raise exception 'Wrong ack'; end if;
  end loop;
  foreach bad in array array['{"account_id":"9"}'::jsonb,'{"phone_number_id":"9"}',
     '{"kind":"image","media_id":"m"}','{"text":"conflict"}'] loop
    begin
      perform aq_intake.store_whatsapp_intake(jsonb_build_array(
        m || '{"message_id":"second"}'::jsonb,m || bad));
      raise exception 'Bad batch accepted';
    exception when invalid_parameter_value or unique_violation then null; end;
  end loop;
end $test$;
reset role;
do $$begin
 if (select count(*) from private.whatsapp_messages)<>1 or
    not exists(select from private.whatsapp_messages where wa_message_id='a' and message_text='sample')
 then raise exception 'Replay or partial write'; end if;
end$$;
rollback;
"""
    run(draft + checks)
    assert run("select to_regnamespace('aq_intake') is null and "
               "to_regrole('aq_text_writer') is null and to_regrole('aq_text_owner') is null "
               "and to_regnamespace('private') is null;").strip() == "t"
    print("PASS: locked staging draft, target/baseline, ACL, source, replay, atomicity, rollback")


check_review()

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
set local aqaba.writer_proof='disposable';
create table private.ci_unrelated (payload text);
revoke all on private.ci_unrelated from public;
@WRITER@
set local role ci_wa_owner;
do $$begin
  if exists(select wa_message_id from public.whatsapp_messages where wa_message_id='fixture')
  then raise exception 'Other source visible'; end if;
end$$;
reset role;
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
# Preserve the foreign source fixture for the RLS read test.
allowed_rpc = rpc.replace('"account_id":"1"', '"account_id":"123456"').replace(
    '"phone_number_id":"2"', '"phone_number_id":"987654"')
batch = allowed_rpc.split("'")[1].replace("fixture", "writer-proof")
writer = (Path(__file__).resolve().parents[1] / "supabase/staging/writer.sql.in").read_text()
run(proof.replace("@WRITER@", writer.replace("@TARGET@", "inet_client_addr() is null")).replace("@BATCH@", batch))
assert run(export) == snapshot
print("PASS: dedicated writer RPC only, denied direct access and membership, replay, conflict and rollback")

from writer_tcp import exercise
bins = sorted(Path("/usr/lib/postgresql").glob("*/bin/initdb"))
if not bins:
    raise SystemExit("Runner lacks PostgreSQL server binaries")
# Python 3.13 Linux runner only. Pin the pure Python PyPI wheel, use system libpq.
import tempfile
with tempfile.TemporaryDirectory() as driver:
    pin = Path(driver) / "pin.txt"
    pin.write_text("psycopg==3.2.13 --hash=sha256:a481374514f2da627157f767a9336705ebefe93ea7a0522a6cbacba165da179a\n")
    subprocess.run([sys.executable, "-m", "pip", "--isolated", "install",
                    "--index-url", "https://pypi.org/simple", "--only-binary=:all:",
                    "--no-deps", "--target", driver, "--require-hashes", "-r", str(pin)], check=True)
    sys.path.insert(0, driver)
    def proxy_check(data, password, read):
        from test_proxy_boundary import ProxyBoundary
        with tempfile.TemporaryDirectory(dir="/tmp") as root:
            ProxyBoundary().exercise(Path(root), (Path(data), password, read))

    exercise(bins[-1].parent, package(), writer, allowed_rpc, tls=True, after_tls=proxy_check)
