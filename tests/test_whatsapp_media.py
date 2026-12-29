from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock

from test_whatsapp_inbox import CONFIG, message, payload, signature
from whatsapp_audio import FixtureSpeech
from whatsapp_media import Download, OfflineWorker, PrivateMedia, Source
from whatsapp_webhook_wsgi import PATH, create_application

# One pixel and 20 ms of generated silence.
PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
OGG = b64decode(
    "T2dnUwACAAAAAAAAAAAu9taRAAAAAG0+J9QBE09wdXNIZWFkAQE4AYC7AAAAAABPZ2dTAAAAAAAAAAAAAC721pEBAAAA"
    "/LokrQE9T3B1c1RhZ3MMAAAATGF2ZjYxLjcuMTAzAQAAAB0AAABlbmNvZGVyPUxhdmM2MS4xOS4xMDEgbGlib3B1"
    "c09nZ1MABPgEAAAAAAAALvbWkQIAAAAUN8WtAgMD+P/++P/+")


def fixture(source):
    data, mime = (OGG, "audio/ogg") if source.media_id == "103" else (PNG, "image/png")
    return Download(source, mime, len(data), sha256(data).hexdigest(), (data[:8], data[8:]))


class MediaTests(TestCase):
    def setUp(self):
        self.queue = []
        self.app = create_application(CONFIG, self.queue.extend)
        self.fetch = Mock(side_effect=fixture)
        self.speech = Mock(return_value="نص خاص")
        self.worker = OfflineWorker(CONFIG.account_id, CONFIG.phone_number_id, self.fetch, FixtureSpeech(self.speech))

    def post(self, raw, valid=True):
        start = Mock()
        body = b"".join(self.app({
            "REQUEST_METHOD": "POST", "PATH_INFO": PATH, "CONTENT_LENGTH": str(len(raw)),
            "wsgi.input": BytesIO(raw), "HTTP_X_HUB_SIGNATURE_256": signature(raw) if valid else "bad"
        }, start))
        self.assertNotIn("نص خاص".encode(), body)
        return int(start.call_args.args[0].split()[0])

    def test_signed_batch_and_replay(self):
        raw = payload(message(), message("image", 2), message("audio", 3))
        self.assertEqual(self.post(raw, False), 403)
        self.assertFalse(self.queue)
        for _ in range(2):
            self.assertEqual(self.post(raw), 200)
        self.assertEqual(list(map(self.worker.process, self.queue)),
                         ["skipped", "saved", "saved", "skipped", "duplicate", "duplicate"])
        self.assertEqual(self.fetch.call_count, 2)
        self.speech.assert_called_once_with(bytes(640), sample_rate=16000, language="ar")
        self.assertNotIn("نص خاص", repr(PrivateMedia("audio/ogg", OGG, "نص خاص")))

    def test_scope_and_concurrent_reuse(self):
        self.post(payload(message("image", 2)))
        msg, = self.queue
        for bad in (replace(msg, account_id="0"), replace(msg, phone_number_id="0"),
                    replace(msg, media_id="https://invalid.example")):
            self.assertEqual(self.worker.process(bad), "rejected")
        self.fetch.assert_not_called()
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(self.worker.process, [replace(msg, message_id=str(i)) for i in range(8)]))
        self.assertEqual(results.count("saved"), 1)
        self.assertEqual(results.count("duplicate"), 7)
        self.fetch.assert_called_once()
        self.assertEqual(self.worker.process(replace(msg, kind="audio")), "rejected")

    def test_bad_downloads_never_saved(self):
        self.post(payload(message("image", 2)))
        msg, = self.queue
        source = Source(msg.account_id, msg.phone_number_id, msg.sender_id, msg.media_id)
        item = fixture(source)
        self.fetch.side_effect = None
        for change in (dict(source=replace(source, sender="other")), dict(mime="audio/ogg"),
                       dict(size=0), dict(size=5242881), dict(size=len(PNG)-1),
                       dict(chunks=(PNG[:8],)), dict(digest="wrong"),
                       dict(chunks=(OGG,), size=len(OGG), digest=sha256(OGG).hexdigest())):
            with self.subTest(fields=list(change)):
                self.fetch.return_value = replace(item, **change)
                self.assertEqual(self.worker.process(msg), "rejected")
        self.fetch.return_value = item
        self.assertEqual(self.worker.process(msg), "saved")
        self.speech.assert_not_called()

    def test_retry_without_partial_save(self):
        self.post(payload(message("audio", 3)))
        msg, = self.queue
        self.fetch.side_effect = TimeoutError("private")
        self.assertEqual(self.worker.process(msg), "retry")
        self.speech.assert_not_called()
        self.fetch.side_effect = fixture
        self.speech.side_effect = [RuntimeError("private"), "", "نص خاص"]
        self.assertEqual([self.worker.process(msg) for _ in range(4)],
                         ["retry", "retry", "saved", "duplicate"])
