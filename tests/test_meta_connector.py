import hmac
import json
from io import BytesIO
from secrets import token_hex
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from test_whatsapp_cloud_media import PNG, body, metadata
from test_whatsapp_inbox import message, payload
from whatsapp_cloud_media import InvalidMedia, Reply, RetryLater, ScriptedHTTP
from whatsapp_media import Source
from whatsapp_meta_test import CALLBACK, HOST, MetaTestConnector, PATH

SETTINGS = dict(META_MODE="isolated-fixture", META_WHATSAPP_ACCOUNT_ID="123456",
                META_WHATSAPP_PHONE_ID="987654", META_GRAPH_VERSION="v1.0",
                META_WEBHOOK_URL=CALLBACK)
# Numeric values are only inputs to the address classifier. No DNS or I/O.
PEER = "8.8.8.8"


def wire(**fields):
    data = metadata().metadata
    data.update(file_size=str(len(PNG)))
    data.update(fields)
    raw = json.dumps(data).encode()
    return Reply(200, chunks=(raw[:5], raw[5:]), content_type="application/json")


class MetaConnectorTests(TestCase):
    def setUp(self):
        guard = patch("socket.socket", side_effect=AssertionError("network disabled"))
        self.socket = guard.start()
        self.addCleanup(guard.stop)
        self.addCleanup(self.socket.assert_not_called)
        self.rows = []
        self.key, self.token = token_hex(32), token_hex(32)
        self.options = dict(app_secret=self.key, verify_token=self.token, store_batch=self.rows.extend)
        self.app = MetaTestConnector(SETTINGS, **self.options)

    def request(self, raw=b"", **extra):
        env = {"wsgi.url_scheme":"https", "HTTP_HOST":HOST, "PATH_INFO":PATH,
               "REQUEST_METHOD":"POST" if raw else "GET", "wsgi.input":BytesIO(raw),
               "CONTENT_TYPE":"application/json", "CONTENT_LENGTH":str(len(raw)),
               "HTTP_X_HUB_SIGNATURE_256":"sha256="+hmac.digest(self.key.encode(),raw,"sha256").hex(),
               **extra}
        start = Mock()
        response = b"".join(self.app(env, start))
        return int(start.call_args.args[0][:3]), response

    def test_closed_and_pinned(self):
        for settings in ({}, *({**SETTINGS,k:"live"} for k in SETTINGS),
                         dict(SETTINGS,META_WEBHOOK_URL=CALLBACK+"?token=x")):
            with self.assertRaises(ValueError):
                MetaTestConnector(settings, **self.options)
        self.assertNotIn(self.key, repr(self.app))

    def test_https_challenge_and_source(self):
        q = urlencode({"hub.mode":"subscribe","hub.challenge":"41","hub.verify_token":self.token})
        self.assertEqual(self.request(QUERY_STRING=q), (200,b"41"))
        self.assertEqual(self.request(QUERY_STRING=q+"x")[0],403)
        for invalid in ({"wsgi.url_scheme":"http","HTTP_X_FORWARDED_PROTO":"https"},
                        {"HTTP_HOST":"localhost"}, {"HTTP_TRANSFER_ENCODING":"chunked"},
                        {"HTTP_X_HUB_SIGNATURE_256":"bad"}, {"CONTENT_TYPE":"text/plain"}):
            self.assertEqual(self.request(payload(message()), **invalid)[0],403)
        for kwargs in (dict(account="1"),dict(phone="2")):
            self.assertEqual(self.request(payload(message(),**kwargs))[0],403)
        self.assertFalse(self.rows)

    def fetch(self, replies, **kw):
        self.assertEqual(self.request(payload(message("image")))[0],200)
        row = self.rows[-1]
        self.client = ScriptedHTTP(replies, **{"addresses":[PEER],"peer":PEER,**kw})
        fetch = self.app.media(row, self.client)
        return fetch(Source(row.account_id,row.phone_number_id,row.sender_id,row.media_id))

    def test_signed_http_chain(self):
        self.assertEqual(self.fetch([wire(),body()]).chunks,(PNG,))
        self.assertEqual([c[1] for c in self.client.calls],["graph.facebook.com","wa-media.invalid"])

    def test_address_set_and_peer(self):
        for addr in ("127.0.0.1","::1","10.0.0.1","169.254.169.254","fd00::1","224.0.0.1","::ffff:127.0.0.1"):
            with self.assertRaises(InvalidMedia):
                self.fetch([wire(),body()],addresses=[PEER,addr])
            self.assertFalse(self.client.calls)
        with self.assertRaises(InvalidMedia):
            self.fetch([wire(),body()],peer="1.1.1.1")

    def test_wire_limits_and_integrity(self):
        for replies in ([wire(file_size=len(PNG)),body()], [wire(sha256="0"*64),body()],
                        [wire(file_size="2"),body()], [wire(),body(mime="image/jpeg")],
                        [wire(url="https://localhost/"),body()], [wire(),Reply(302)],
                        [Reply(200,chunks=(b"x"*16385,),content_type="application/json")],
                        [wire(),Reply(200,chunks=(b"x"*65537,),content_type="image/png")]):
            with self.assertRaises(InvalidMedia):
                self.fetch(replies)

    def test_deadlines_and_redaction(self):
        for ticks in ([0,3],[0,0,0,5],[0,0,0,1,2,3,3,3,3,8]):
            with self.assertRaises(RetryLater):
                self.fetch([wire(),body()],clock=Mock(side_effect=ticks))
        slow = Reply(200,chunks=(bytes([b]) for b in PNG),content_type="image/png")
        with self.assertRaises(RetryLater):
            self.fetch([wire(),slow],clock=Mock(side_effect=[0]*9+[4,8,12,16,20]))
        with self.assertRaises(RetryLater) as result:
            self.fetch([wire(),TimeoutError(self.token)])
        self.assertNotIn(self.token,str(result.exception)+repr(self.client.calls))
        self.assertIsNone(result.exception.__context__)
