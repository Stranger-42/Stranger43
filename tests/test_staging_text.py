"""Ephemeral loopback TLS only. The Supabase writer is replaced before startup."""
import hmac
from http.client import HTTPSConnection
from pathlib import Path
import runpy
import secrets
import socket
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from wsgiref.simple_server import WSGIRequestHandler, make_server

import deployment_config as deployment
import whatsapp_store as store
from test_whatsapp_inbox import message, payload
from whatsapp_webhook_wsgi import PATH

REF = "a"*20
HOST = "text.invalid"
ROUTE = (REF, HOST, "123456", "987654")


class QuietTLS(WSGIRequestHandler):
    def log_message(self, *args):
        pass

    def get_environ(self):
        assert isinstance(self.connection, ssl.SSLSocket)
        env = super().get_environ()
        env["HTTPS"] = "on"
        return env


class LocalTLS(HTTPSConnection):
    def connect(self):
        with_socket = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.sock = self._context.wrap_socket(with_socket, server_hostname=self.host)


class TextStagingTests(TestCase):
    def setUp(self):
        self.key = secrets.token_hex(32)
        self.token = secrets.token_hex(32)
        self.settings = dict(META_MODE="staging-text", META_WEBHOOK_URL="https://"+HOST+PATH,
                             META_TEXT_CONFIRM="text-only:"+":".join(ROUTE),
                             META_WHATSAPP_ACCOUNT_ID=ROUTE[2], META_WHATSAPP_PHONE_ID=ROUTE[3],
                             META_APP_SECRET=self.key, META_VERIFY_TOKEN=self.token,
                             AQABA_STAGING_REF=REF, AQABA_STAGING_URL=f"https://{REF}.supabase.co",
                             AQABA_STAGING_INTAKE_CONFIRM="intake-staging:"+REF,
                             AQABA_STAGING_INTAKE_SECRET_KEY="sb_secret_"+secrets.token_hex(32))

    def test_review_and_exact_route_required_before_start(self):
        self.assertFalse(store.APPROVED_TEXT_ROUTES)
        with patch.object(store,"build_opener") as opener:
            with self.assertRaises(ValueError):
                store.create_staging_application(self.settings.get)
            with patch.object(deployment,"APPROVED_STAGING_REFS",{REF,deployment.PRODUCTION_REF}):
                with self.assertRaises(ValueError):
                    store.create_staging_application(self.settings.get)
                with patch.object(store,"APPROVED_TEXT_ROUTES",{ROUTE}):
                    for field in self.settings:
                        with self.subTest(field=field), self.assertRaises(ValueError):
                            store.create_staging_application({**self.settings,field:None}.get)
                    for field,value in (("META_MODE","production"),("META_WHATSAPP_ACCOUNT_ID","1"),
                                        ("META_WHATSAPP_PHONE_ID","2"),("AQABA_STAGING_REF",deployment.PRODUCTION_REF),
                                        ("META_WEBHOOK_URL","https://other.invalid"+PATH),
                                        ("META_VERIFY_TOKEN",self.key)):
                        with self.assertRaises(ValueError):
                            store.create_staging_application({**self.settings,field:value}.get)
            opener.assert_not_called()

    def test_verified_tls_and_signed_text_only(self):
        writer = Mock()
        with patch.dict("os.environ", self.settings, clear=True), patch.object(
                deployment,"APPROVED_STAGING_REFS",{REF}), patch.object(
                store,"APPROVED_TEXT_ROUTES",{ROUTE}), patch.object(
                store,"create_staging_store",return_value=writer):
            app = runpy.run_module("whatsapp_staging_wsgi")["application"]
        with TemporaryDirectory() as folder:
            cert, key = (str(Path(folder)/name) for name in ("cert.pem","key.pem"))
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN="+HOST,"-addext","subjectAltName=DNS:"+HOST,
                            "-keyout",key,"-out",cert],check=True,capture_output=True,timeout=20)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert,key)
            trust = ssl.create_default_context(cafile=cert)
            with make_server("127.0.0.1",0,app,handler_class=QuietTLS) as server:
                server.socket = tls.wrap_socket(server.socket,server_side=True)
                thread = Thread(target=server.serve_forever,daemon=True)
                thread.start()

                def request(raw=None, query="", **headers):
                    conn = LocalTLS(HOST,server.server_port,context=trust,timeout=5)
                    fields = {"Host":HOST, "Content-Type":"application/json"}
                    if raw:
                        fields["X-Hub-Signature-256"]="sha256="+hmac.digest(self.key.encode(),raw,"sha256").hex()
                    try:
                        conn.request("POST" if raw else "GET",PATH+query,raw,{**fields,**headers})
                        reply = conn.getresponse()
                        return reply.status,reply.read()
                    finally:
                        conn.close()

                try:
                    query = "?"+urlencode({"hub.mode":"subscribe","hub.verify_token":self.token,
                                           "hub.challenge":"75"})
                    self.assertEqual(request(query=query),(200,b"75"))
                    self.assertEqual(request(query=query+"&extra=x")[0],400)
                    raw = payload(message())
                    self.assertEqual(request(raw,Host="wrong.invalid")[0],403)
                    self.assertEqual(request(raw,**{"X-Forwarded-Proto":"https"})[0],403)
                    self.assertEqual(request(raw,query="?x=y")[0],403)
                    self.assertEqual(request(payload(message(),phone="2"))[0],403)
                    self.assertEqual(request(payload(message(),message("image",2)))[0],400)
                    self.assertEqual(request(payload(message("audio")))[0],400)
                    writer.assert_not_called()
                    self.assertEqual(request(raw),(200,b"OK"))
                    self.assertEqual(writer.call_args.args[0][0].kind,"text")
                    writer.side_effect = RuntimeError(self.token)
                    self.assertEqual(request(raw),(503,b"Retry later"))
                finally:
                    server.shutdown()
                    thread.join()
