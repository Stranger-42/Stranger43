from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from unittest import TestCase
from unittest.mock import Mock, patch

from test_whatsapp_inbox import CONFIG, message, payload, signature
from test_whatsapp_media import PNG, OGG
from whatsapp_inbox import receive_webhook
from whatsapp_media import InvalidMedia, OfflineWorker, Source
from whatsapp_cloud_media import CloudMediaFixture, Reply, RetryLater, ScriptedTransport

URL = "https://wa-media.invalid/private?sig=signed-fixture"


def metadata(data=PNG, mime="image/png", **changes):
    fields = dict(id="101", messaging_product="whatsapp", url=URL, mime_type=mime,
                  file_size=len(data), sha256=sha256(data).hexdigest())
    return Reply(200, {**fields, **changes})


def body(data=PNG, mime="image/png"):
    return Reply(200, chunks=(data[:4], data[4:]), content_type=mime)


class CloudMediaTests(TestCase):
    def build(self, replies, kind="image", **kwargs):
        raw = payload(message(kind))
        inbox = []
        self.assertEqual(receive_webhook(raw, signature(raw), CONFIG, inbox.extend).status, 200)
        self.record, = inbox
        self.source = Source(CONFIG.account_id, CONFIG.phone_number_id, self.record.sender_id, "101")
        self.transport = ScriptedTransport(replies)
        return CloudMediaFixture(self.record, account=CONFIG.account_id, phone=CONFIG.phone_number_id,
                                 version="v1.0", transport=self.transport, **kwargs)

    def test_signed_message_worker_replay_and_endpoint(self):
        with patch("socket.socket", side_effect=AssertionError("network disabled")):
            fetch = self.build([metadata(), body()])
            self.assertEqual(fetch._endpoint, "https://graph.facebook.com/v1.0/101?phone_number_id=987654")
            worker = OfflineWorker(CONFIG.account_id, CONFIG.phone_number_id, fetch, Mock())
            self.assertEqual(worker.process(self.record), "saved")
            self.assertEqual(worker.process(self.record), "duplicate")
            self.assertEqual(self.transport.calls, [("GET", host, "bearer", False)
                                                   for host in ("graph.facebook.com", "wa-media.invalid")])

    def test_allowed_formats(self):
        for data, mime, kind in ((PNG, "image/png", "image"), (b"\xff\xd8\xffabc\xff\xd9", "image/jpeg", "image"),
                                 (OGG, "audio/ogg", "audio"), (OGG, "audio/ogg; codecs=opus", "audio")):
            fetch = self.build([metadata(data, mime, url="https://wa-media.invalid:443/file"), body(data, mime)], kind)
            self.assertEqual(fetch(self.source).chunks, (data,))

    def test_untrusted_inputs_do_not_reach_transport(self):
        fetch = self.build([])
        for field in ("media_id", "sender", "account", "phone"):
            with self.assertRaises(InvalidMedia):
                fetch(replace(self.source, **{field: "1234"}))
        for change in (dict(media_id=URL), dict(media_id="../22"), dict(phone_number_id="9")):
            with self.assertRaises(InvalidMedia):
                CloudMediaFixture(replace(self.record, **change), account=CONFIG.account_id,
                                  phone=CONFIG.phone_number_id, version="v1.0", transport=self.transport)
        with self.assertRaises(InvalidMedia):
            CloudMediaFixture(self.record, account=CONFIG.account_id, phone=CONFIG.phone_number_id,
                              version="v1.0", transport=Mock())
        self.assertFalse(self.transport.calls)

    def test_bad_hosts_and_credentials(self):
        for url in ("http://wa-media.invalid/a", "https://localhost/a", "https://127.0.0.1/a",
                    "https://[::1]/a", "https://wa-media.invalid:8080/a", "https://x.wa-media.invalid/a",
                    "https://wa-media.invalid.evil.invalid/a", "https://x@wa-media.invalid/a",
                    "https://wa-media.invalid@evil.invalid/a", "https://wa-media.invalid\\@other/a",
                    URL + "#x", URL + "&%61ccess_token=x", URL + "&x=synthetic-test-only",
                    URL + "%0a", "https://wa-media.invalid//bad", "https://graph.facebook.com/a"):
            with self.subTest(host=url.split("?")[0]):
                fetch = self.build([metadata(url=url)])
                with self.assertRaises(InvalidMedia):
                    fetch(self.source)
                self.assertEqual(len(self.transport.calls), 1)

    def test_decimal_text_size_is_bounded_and_unambiguous(self):
        fetch = self.build([metadata(file_size=str(len(PNG))), body()])
        self.assertEqual(fetch(self.source).size, len(PNG))
        for raw in ("", "0", "01", "-1", "+1", "1.5", "1e2", " 10", "١٢", "9"*5000, "5242881"):
            fetch = self.build([metadata(file_size=raw)])
            with self.assertRaises(InvalidMedia):
                fetch(self.source)
            self.assertEqual(len(self.transport.calls), 1)

    def test_metadata_limits(self):
        for fields in (dict(id="102"), dict(messaging_product="other"), dict(file_size=True),
                       dict(file_size=0), dict(file_size=5242881), dict(sha256="x"), dict(mime_type="image/gif"),
                       dict(mime_type="audio/ogg")):
            fetch = self.build([metadata(**fields)])
            with self.assertRaises(InvalidMedia):
                fetch(self.source)
            self.assertEqual(len(self.transport.calls), 1)

    def test_corrupt_or_oversized_stream(self):
        for pair in ([metadata(), body(PNG + b"x")], [metadata(), body(PNG[:-1])],
                     [metadata(sha256="0"*64), body()], [metadata(), body(mime="image/jpeg")],
                     [metadata(b"not-image"), body(b"not-image")]):
            fetch = self.build(pair)
            with self.assertRaises(InvalidMedia):
                fetch(self.source)

    def test_redirects_at_both_steps(self):
        for reply in (Reply(301), Reply(307), replace(metadata(), redirected=True), Reply(404, redirected=True)):
            for prefix in ([], [metadata()]):
                fetch = self.build(prefix + [reply])
                with self.assertRaises(InvalidMedia):
                    fetch(self.source)
                self.assertEqual(len(self.transport.calls), len(prefix)+1)

    def test_one_refresh_and_expiration(self):
        fetch = self.build([metadata(), Reply(404), metadata(url=URL+"2"), body()])
        self.assertEqual(fetch(self.source).chunks, (PNG,))
        self.assertEqual(len(self.transport.calls), 4)
        fetch = self.build([metadata(), Reply(404)]*3)
        with self.assertRaisesRegex(InvalidMedia, "not_found"):
            fetch(self.source)
        self.assertEqual(len(self.transport.calls), 4)
        fetch = self.build([metadata(), metadata(), body()], clock=Mock(side_effect=[0,300,301,302]))
        self.assertEqual(fetch(self.source).chunks, (PNG,))
        self.assertEqual(len(self.transport.calls), 3)

    def test_errors_do_not_spin_or_leak(self):
        secret = "synthetic-test-only " + URL + " 962700000000"
        for reply, error, code in ((Reply(429), RetryLater, "rate_limited"), (Reply(503), RetryLater, "provider_unavailable"),
                                   (Reply(404), InvalidMedia, "not_found"), (Reply(401), InvalidMedia, "rejected"),
                                   (TimeoutError(secret), RetryLater, "temporary_failure"),
                                   (RuntimeError(secret), InvalidMedia, "rejected")):
            fetch = self.build([reply])
            output = StringIO()
            with redirect_stdout(output), redirect_stderr(output), self.assertRaises(error) as exc:
                fetch(self.source)
            self.assertEqual(str(exc.exception), code)
            self.assertIsNone(exc.exception.__context__)
            self.assertEqual(len(self.transport.calls), 1)
            self.assertEqual(output.getvalue(), "")
            for private in secret.split():
                self.assertNotIn(private, repr((fetch, self.transport.calls, metadata(), exc.exception)))
