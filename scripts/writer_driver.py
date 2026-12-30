"""Only called by the disposable PostgreSQL test. No application registration."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch


def native_tls(data):
    for name in ("writer.localhost", "untrusted.localhost"):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-days", "1", "-subj", "/CN=" + name, "-addext", "subjectAltName=DNS:" + name,
                        "-keyout", name + ".key", "-out", name + ".crt"],
                       cwd=data, check=True, capture_output=True)
    Path(data, "writer.localhost.key").chmod(0o600)
    with Path(data, "postgresql.conf").open("a") as f:
        f.write("\nssl=on\nssl_cert_file='writer.localhost.crt'\nssl_key_file='writer.localhost.key'\n")
    hba = Path(data, "pg_hba.conf")
    hba.write_text("hostnossl all all 127.0.0.1/32 reject\n" + hba.read_text())


def check_factory(data, password):
    """Reuse only the ephemeral SCRAM server. Never resolve a remote name."""
    import hashlib
    import psycopg
    import whatsapp_writer_tls as factory
    from whatsapp_writer_config import reviewed_endpoint

    ref = "a" * 20
    ca = Path(data, "writer.localhost.crt").read_bytes()
    wrong = Path(data, "untrusted.localhost.crt").read_bytes()

    def loopback(**kwargs):
        endpoint = reviewed_endpoint(**kwargs)
        return endpoint | dict(hostaddr="127.0.0.1", host=hostname, port=57431)

    def build(cert):
        pins = {ref: hashlib.sha256(cert).hexdigest()}
        with patch.object(factory, "_ROOTS", pins):
            return factory.staging_factory(ref=ref, ca=cert, password=password)

    def denied(connect):
        try:
            connect().close()
        except factory.WriterUnavailable as exc:
            assert exc.__context__ is None and password not in str(exc)
        else:
            raise AssertionError("Unexpected writer connection")

    hostname = "writer.localhost"
    with patch("whatsapp_writer_config.TEXT_STAGING_REFS", {ref}), \
            patch.object(factory, "reviewed_endpoint", loopback):
        connect = build(ca)
        db = connect()
        try:
            with db.cursor() as cur:
                cur.execute("select current_user")
                assert cur.fetchone() == ("aq_text_writer",)
            db.rollback()
        finally:
            db.close()
        denied(build(wrong))
        hostname = "wrong.localhost"
        denied(build(ca))
        hostname = "writer.localhost"
        real = psycopg.connect

        def unexpected_session(**options):
            assert options["user"] == "aq_text_writer"
            return real(**(options | {"user": "ci_wa_writer"}))

        with patch.object(psycopg, "connect", unexpected_session):
            denied(connect)
        connect().close()
    print("PASS: unregistered writer factory native TLS/SCRAM, wrong CA, host and role rejected")


def check_driver(data, password, read, tls):
    import psycopg
    from whatsapp_writer_wsgi import writer_application
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from test_whatsapp_inbox import message, payload
    from test_writer_wsgi import ARGS, post, reviewed

    assert psycopg.__version__ == "3.2.13"
    options = dict(hostaddr="127.0.0.1", host="writer.localhost", port=57431,
                   dbname="postgres", user="ci_wa_writer", password=password,
                   connect_timeout=4, gssencmode="disable", sslmode="disable")
    if tls:
        options.update(sslmode="verify-full", sslrootcert=str(Path(data, "writer.localhost.crt")))
        for change, reason in [
            (dict(host="wrong.localhost"), "does not match"),
            (dict(sslrootcert=str(Path(data, "untrusted.localhost.crt"))), "certificate verify failed"),
            (dict(sslmode="disable"), "rejects connection"),
        ]:
            try:
                with psycopg.connect(**(options | change)):
                    raise AssertionError("Unsafe connection")
            except psycopg.OperationalError as exc:
                if reason not in str(exc):
                    raise AssertionError("Unexpected TLS rejection") from None
        print("PASS: native verify-full rejected wrong CA, hostname and plaintext")

    sessions = []

    def connect():
        db = psycopg.connect(**options)
        assert db.pgconn.ssl_in_use == tls
        sessions.append(db)
        return db

    # Bypass webhook validation deliberately. Exercise the actual database boundary.
    from psycopg.types.json import Jsonb
    good = dict(account_id="123456", phone_number_id="987654", message_id="scope.good",
                sender_id="fixture", kind="text", timestamp=1, text="fixture", media_id="")
    for change in (dict(account_id="1"), dict(phone_number_id="2"),
                   dict(kind="image", media_id="fixture")):
        bad = dict(good, message_id="scope.bad", **change)
        for records in ([bad], [good, bad]):
            with connect() as db:
                try:
                    db.execute("select ci_intake.store_whatsapp_intake(%s)", (Jsonb(records),))
                except psycopg.errors.InsufficientPrivilege as exc:
                    if "row-level security" not in str(exc):
                        raise AssertionError("Expected policy denial") from None
                    db.rollback()
                else:
                    raise AssertionError("Unapproved scope accepted")
            assert read("select count(*) from public.whatsapp_messages where wa_message_id like 'scope.%';") == "0"
    with connect() as db:
        try:
            db.execute("alter policy ci_insert on public.whatsapp_messages with check (true)")
        except psycopg.errors.InsufficientPrivilege:
            db.rollback()
        else:
            raise AssertionError("Writer controls scope")
    print("PASS: RPC account, phone and media denied individually and in mixed batches, no partial rows or policy edits")
    sessions.clear()
    with reviewed(connect):
        app = writer_application(**ARGS)
    for batch, expected in [
        ([message()], 200), ([message()], 200),
        ([message(number=2), message(text={"body": "conflict"})], 503),
    ]:
        raw = payload(*batch)
        assert post(app, raw)[0] == expected
        assert sessions[-1].closed
        assert read("select wa_message_id from public.whatsapp_messages "
                    "where wa_message_id like 'wamid.synthetic.%';") == "wamid.synthetic.1"
    assert len(sessions) == 3
    with connect() as db:
        try:
            db.execute("select * from public.whatsapp_messages")
            raise AssertionError("Direct access")
        except psycopg.errors.InsufficientPrivilege:
            db.rollback()
    print("PASS: WSGI Psycopg signed webhook 200/200/503, committed replay, atomic conflict and denied read")


def run_isolated(data, password, read, tls):
    with patch.dict(os.environ, {"HOME": data, "PATH": "/usr/bin:/bin", "LC_ALL": "C"}, clear=True):
        check_driver(data, password, read, tls)
        if tls:
            check_factory(data, password)
