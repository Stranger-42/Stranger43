"""Disposable GitHub runner only. Optional writer fixture only in the private Gunicorn child."""
import hashlib
import http.client
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from urllib.request import urlopen

CADDY = "https://github.com/caddyserver/caddy/releases/download/v2.10.2/caddy_2.10.2_linux_amd64.tar.gz"
SHA = "5c218bc34c9197369263da7e9317a83acdbd80ef45d94dca5eff76e727c67cdd"
PINS = """gunicorn==23.0.0 --hash=sha256:ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d
packaging==25.0 --hash=sha256:29572ef2b1f17581046b3a2227d5c611fb25ec70ca1ba8554b24b0e69331a484
"""
CONFIG = """
{
    admin off
    auto_https off
    persist_config off
    log default {
        format filter {
            wrap json
            fields {
                request delete
            }
        }
    }
}
https://:18443 {
    bind 127.0.0.1
    tls cert.pem key.pem
    route {
        @bad not host 127.0.0.1
        respond @bad 403
        @spoof header Forwarded *
        respond @spoof 403
        @proto header X-Forwarded-Proto *
        respond @proto 403
        @host header X-Forwarded-Host *
        respond @host 403
        handle /webhooks/whatsapp {
            reverse_proxy unix/@SOCKET@ {
                header_up -Forwarded
                header_up -X-Forwarded-*
                header_up X-Edge-Scheme https
            }
        }
        handle {
            respond 404
        }
    }
}
"""
BACKEND = """
from urllib.parse import parse_qs
def app(e, start):
    clean = (e['wsgi.url_scheme']=='https' and e['HTTP_HOST']=='127.0.0.1:18443'
             and e.get('HTTP_X_EDGE_SCHEME')=='https'
             and not any(k=='HTTP_FORWARDED' or k.startswith('HTTP_X_FORWARDED_') for k in e))
    code, body = '403 Forbidden', b''
    if clean and e['REQUEST_METHOD']=='GET':
        code = '200 OK'
        body = parse_qs(e['QUERY_STRING'])['hub.challenge'][0].encode()
    elif clean and e['wsgi.input'].read(int(e['CONTENT_LENGTH'])) and e.get('HTTP_X_PROBE'):
        code, body = '503 Service Unavailable', b'Retry later'
    start(code, [('Content-Length',str(len(body)))])
    return [body]
"""


WRITER = """
import os
from dataclasses import replace
from unittest.mock import patch
import psycopg
import test_writer_wsgi as fixture

password = os.environ.pop("TEST_PASSWORD")
ca = os.environ.pop("TEST_CA")
host = "127.0.0.1:18443"

def connect():
    return psycopg.connect(hostaddr="127.0.0.1", host="writer.localhost", port=57431,
                           dbname="postgres", user="ci_wa_writer", password=password,
                           connect_timeout=4, gssencmode="disable", sslmode="verify-full", sslrootcert=ca)

config = replace(fixture.CONFIG, verify_token=os.environ.pop("TEST_TOKEN"))
route = (fixture.REF, host, *fixture.ROUTE[2:])
with patch.object(fixture, "ROUTE", route), fixture.reviewed(connect):
    app = fixture.gateway.writer_application(ref=fixture.REF, config=config, schema="ci_intake",
                                             callback="https://" + host + fixture.gateway.PATH)
"""


def signed_requests(request, path, header, body, read, marks):
    from test_whatsapp_inbox import message, payload, signature

    # Sequence advancement survives rollback and proves the deferred trigger ran.
    read("""
        create sequence public.commit_probe;
        create function public.fail_probe() returns trigger language plpgsql
        security definer set search_path = pg_catalog as $$
        begin
          perform nextval('public.commit_probe');
          raise exception 'synthetic commit failure';
        end $$;
        create constraint trigger fail_commit after insert on public.whatsapp_messages
        deferrable initially deferred for each row when (new.wa_message_id='wamid.synthetic.91')
        execute function public.fail_probe();
    """)
    rows = "select message_text from public.whatsapp_messages where wa_message_id in " \
           "('wamid.synthetic.90','wamid.synthetic.91','wamid.synthetic.92');"
    for number, spoof, expected in [(92, True, 403), (90, False, 200), (90, False, 200), (91, False, 503)]:
        raw = payload(message(number=number, text={"body": body}))
        signed = signature(raw)
        marks.append(signed)
        headers = {"Content-Type": "application/json", "X-Hub-Signature-256": signed, "X-Probe": header}
        if spoof:
            headers["X-Forwarded-Proto"] = "https"
        status, response = request(path, headers, raw)
        if status != expected or any(m.encode() in response for m in marks):
            raise AssertionError(f"Unexpected writer response at {number}: {status}")
        if read(rows) != ("" if spoof else body):
            raise AssertionError("Unexpected committed rows")
    if read("select is_called from public.commit_probe;") != "t":
        raise AssertionError("Commit failure not exercised")


@unittest.skipUnless(os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("GITHUB_JOB") == "validate",
                     "requires disposable Linux runner")
class ProxyBoundary(unittest.TestCase):
    def test_proxy(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            self.exercise(Path(tmp))

    def exercise(self, root, writer=None):
        with urlopen(CADDY, timeout=45) as response:
            archive = response.read(64 << 20)
        self.assertEqual(hashlib.sha256(archive).hexdigest(), SHA)
        (root / "release").write_bytes(archive)
        with tarfile.open(root / "release", "r:gz") as tar:
            (root / "caddy").write_bytes(tar.extractfile("caddy").read())
        (root / "caddy").chmod(0o700)
        (root / "pins").write_text(PINS)
        subprocess.run([sys.executable, "-m", "pip", "--isolated", "install", "--no-deps",
                        "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
                        "--require-hashes", "-r", "pins", "--target", "libs"], cwd=root, check=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", "key.pem", "-out", "cert.pem"], cwd=root, check=True, capture_output=True)
        sock = str(root / "private.sock")
        (root / "Caddyfile").write_text(CONFIG.replace("@SOCKET@", sock))
        (root / "probe.py").write_text(WRITER if writer else BACKEND)
        (root / "gun.py").write_text("""
secure_scheme_headers = {'X-EDGE-SCHEME':'https'}
forwarded_allow_ips = '127.0.0.1'
accesslog = '-'
access_log_format = 'probe-status=%(s)s'
umask = 0o077
""")
        env = dict(PATH="/usr/bin:/bin", HOME=str(root), PYTHONPATH=str(root / "libs"))
        ctx = ssl.create_default_context(cafile=str(root / "cert.pem"))
        path = "/webhooks/whatsapp"
        token, header, body = [secrets.token_hex(16) for _ in range(3)]
        challenge = str(secrets.randbits(96))
        query = path + "?hub.mode=subscribe&hub.verify_token=" + token + "&hub.challenge=" + challenge

        def request(url, headers=None, data=None):
            client = http.client.HTTPSConnection("127.0.0.1", 18443, context=ctx, timeout=5)
            try:
                client.request("POST" if data else "GET", url, body=data, headers=headers or {})
                resp = client.getresponse()
                return resp.status, resp.read()
            finally:
                client.close()

        marks = [token, header, body, challenge]
        gun_env = env.copy()
        if writer:
            import psycopg
            data, password, read = writer
            repo = Path(__file__).resolve().parents[1]
            libs = [root / "libs", repo, repo / "tests", Path(psycopg.__file__).resolve().parents[1]]
            gun_env.update(PYTHONPATH=os.pathsep.join(map(str, libs)), TEST_PASSWORD=password,
                           TEST_TOKEN=token, TEST_CA=str(data / "writer.localhost.crt"))
            marks.append(password)
        processes = []

        def launch(log, *cmd):
            with (root / log).open("wb") as out:
                process = subprocess.Popen(cmd, env=gun_env if log == "backend.log" else env, cwd=root, stdout=out, stderr=out)
            processes.append(process)
            return process

        try:
            gun = launch("backend.log", sys.executable, "-m", "gunicorn", "-c", "gun.py",
                         "--bind", "unix:" + sock, "probe:app")
            for _ in range(100):
                if Path(sock).is_socket():
                    break
                time.sleep(.05)
            self.assertTrue(Path(sock).is_socket())
            subprocess.run(["sudo", "-n", "-u", "nobody", "/usr/bin/python3", "-I", "-c",
                            "import socket,sys\ns=socket.socket(socket.AF_UNIX)\n"
                            "try: s.connect(sys.argv[1])\nexcept PermissionError: sys.exit(0)\nsys.exit(1)", sock],
                           cwd="/tmp", check=True)
            edge = launch("edge.log", "./caddy", "run", "--config", "Caddyfile")
            for _ in range(100):
                self.assertIsNone(edge.poll(), "Caddy failed to start")
                try:
                    request("/ready")
                    break
                except ConnectionRefusedError:
                    time.sleep(.05)
            self.assertEqual(request(query), (200, challenge.encode()))
            for key in ("Forwarded", "X-Forwarded-Host", "X-Forwarded-Proto"):
                self.assertEqual(request(query, {key: header})[0], 403)
            self.assertEqual(request(query, {"X-Edge-Scheme": "http", "X-Forwarded-Probe": header}),
                             (200, challenge.encode()))
            self.assertEqual(request(query, {"Host": "wrong.invalid"})[0], 403)
            self.assertEqual(request(path + "/bad")[0], 404)
            if writer:
                signed_requests(request, path, header, body, read, marks)
            else:
                self.assertEqual(request(path, {"X-Probe": header}, body), (503, b"Retry later"))
            gun.terminate()
            gun.wait(timeout=10)
            self.assertEqual(request(query, {"X-Probe": header})[0], 502)
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
        backend = (root / "backend.log").read_text()
        edge_log = (root / "edge.log").read_text()
        self.assertEqual(backend.count("probe-status="), 5 if writer else 3)
        self.assertIn("probe-status=503", backend)
        self.assertIn("502", edge_log)
        database = (data.parent / "server.log").read_text() if writer else ""
        for mark in marks:
            self.assertFalse(mark in backend or mark in edge_log or mark in database, "Canary leaked")
        if writer:
            print("PASS: HTTPS to writer WSGI to Psycopg TLS, spoof 403, signed replay 200 twice one row, "
                  "deferred commit failure 503 rolled back, clean edge/backend/database logs")
        print("PASS: Caddy TLS, private Gunicorn socket, header isolation, 503/502 and clean captured logs")
