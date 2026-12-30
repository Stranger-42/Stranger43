"""Synthetic CI only. Separate loopback cluster with minimal Supabase stubs."""
from pathlib import Path
import secrets
import subprocess
import tempfile

BASE = """
create role anon;
create role authenticated;
create role service_role bypassrls;
create schema auth;
create table auth.users(id uuid);
create schema storage;
create table storage.buckets(id text, name text, public boolean,
 file_size_limit bigint, allowed_mime_types text[]);
create table storage.objects(bucket_id text);
alter table storage.objects enable row level security;
"""


def exercise(bin_dir, inbox, writer, rpc, *, tls=False, after_tls=None):
    from writer_driver import native_tls, run_isolated
    with tempfile.TemporaryDirectory(prefix="wa-") as root:
        data = root + "/data"
        env = {"PATH": "/usr/bin:/bin", "HOME": root, "LC_ALL": "C",
               "PGCONNECT_TIMEOUT": "4", "PGPORT": "57431"}

        def call(tool, *args, sql="", password=None, denied=None):
            result = subprocess.run(
                [str(bin_dir / tool), *args], input=sql, text=True, capture_output=True,
                env=env if password is None else dict(env, PGPASSWORD=password), timeout=45)
            if denied:
                if not result.returncode or denied not in result.stderr:
                    raise RuntimeError("Missing rejection: " + denied)
            elif result.returncode:
                raise RuntimeError("Disposable command failed: " + tool)
            return result.stdout.strip()

        admin_password = secrets.token_hex(32)
        pwfile = Path(root) / "init"
        pwfile.write_text(admin_password)
        call("initdb", "-D", data, "-U", "postgres", "--pwfile=" + str(pwfile),
             "--auth=scram-sha-256", "--no-locale", "-E", "UTF8")
        pwfile.unlink()
        if tls:
            native_tls(data)
            env["PGSSLMODE"] = "require"
        call("pg_ctl", "-D", data, "-l", root + "/server.log", "-o",
             "-c unix_socket_directories= -h 127.0.0.1 -p 57431 -c password_encryption=scram-sha-256", "-w", "start")
        try:
            common = ["-XqAtw", "-v", "ON_ERROR_STOP=1", "-d", "postgres"]
            admin = [*common, "-h", "127.0.0.1", "-U", "postgres"]
            tcp = [*common, "-h", "127.0.0.1", "-U", "ci_wa_writer"]
            local = "inet_client_addr() = inet '127.0.0.1' and inet_server_port() = 57431"
            inbox = inbox.replace("@TARGET@", local)
            writer = writer.replace("@TARGET@", local)
            secret = secrets.token_hex(32)
            call("psql", *admin, password=admin_password, sql=BASE + inbox + "set role service_role;" + rpc +
                 "reset role; begin; set local aqaba.writer_proof='disposable';\n" + writer +
                 f"alter role ci_wa_writer login password '{secret}'; commit;")
            call("psql", *tcp, sql="select 1", password=secrets.token_hex(32),
                 denied="password authentication failed")
            for query in ("set role ci_wa_owner", "set role postgres", "set role service_role",
                          "select * from public.whatsapp_messages",
                          "update public.whatsapp_messages set message_text=null",
                          "delete from public.whatsapp_messages",
                          "insert into public.whatsapp_messages default values"):
                call("psql", *tcp, sql=query + ";", password=secret, denied="permission denied")
            send = rpc.replace("public.", "ci_intake.").replace("fixture", "tcp-synthetic")
            for _ in range(2):
                ack = call("psql", *tcp, password=secret, sql="select session_user;" + send)
                if ack.splitlines() != ["ci_wa_writer", "1"]:
                    raise RuntimeError("Writer acknowledgement failed")
            if call("psql", *admin, password=admin_password, sql="select count(*) from public.whatsapp_messages "
                    "where wa_message_id='tcp-synthetic';") != "1":
                raise RuntimeError("Duplicate or missing intake")
            print("PASS: SCRAM TCP login, bad password denied, direct DML and SET ROLE denied, replay")
            def read(sql):
                return call("psql", *admin, password=admin_password, sql=sql)

            if tls:
                call("psql", *admin, password=admin_password,
                     sql=f"create role aq_text_writer login noinherit password '{secret}';")
            run_isolated(data, secret, read, tls)
            if tls and after_tls:
                after_tls(data, secret, read)
        finally:
            call("pg_ctl", "-D", data, "-m", "immediate", "-w", "stop")
