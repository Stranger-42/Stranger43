from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from urllib.parse import urlencode

from whatsapp_webhook_wsgi import create_application, PATH
from whatsapp_inbox import MAX_BODY_BYTES
from test_whatsapp_inbox import CONFIG, payload, message, signature


class WSGITests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic-test-inbox.sqlite"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE inbox (account TEXT, phone TEXT, id TEXT, body TEXT, PRIMARY KEY (account, phone, id))")
        # Local durable synthetic-fixture sink only, not a production adapter.
        def persist(batch):
            with sqlite3.connect(self.path) as db:
                db.executemany("INSERT INTO inbox VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                               [(msg.account_id, msg.phone_number_id, msg.message_id, msg.text) for msg in batch])
        self.store = Mock(side_effect=persist)
        self.app = create_application(CONFIG, self.store)

    def request(self, method="POST", raw=b"", **extra):
        environment = {"REQUEST_METHOD": method, "PATH_INFO": PATH, "QUERY_STRING": "",
                       "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw),
                       "HTTP_X_HUB_SIGNATURE_256": signature(raw), **extra}
        start = Mock()
        body = b"".join(self.app(environment, start))
        status, headers = start.call_args.args
        return int(status.split()[0]), body, dict(headers)

    def test_get_handshake_response(self):
        query = urlencode({"hub.mode": "subscribe", "hub.verify_token": CONFIG.verify_token, "hub.challenge": "123"})
        status, body, headers = self.request("GET", QUERY_STRING=query)
        self.assertEqual((status, body), (200, b"123"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.request("GET", QUERY_STRING=query + "&hub.challenge=456")[0], 400)
        self.store.assert_not_called()

    def test_post_replay_commits_one_persistent_row(self):
        raw = payload(message())
        self.assertEqual(self.request(raw=raw)[0], 200)
        self.assertEqual(self.request(raw=raw)[0], 200)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 1)

    def test_post_rejects_invalid_signature(self):
        self.assertEqual(self.request(raw=payload(message()), HTTP_X_HUB_SIGNATURE_256="invalid")[0], 403)
        self.store.assert_not_called()

    def test_post_rejects_bad_or_missing_length(self):
        for length, expected in (("", 411), ("-1", 400), ("abc", 400), (str(MAX_BODY_BYTES+1), 413), ("99", 400)):
            self.assertEqual(self.request(raw=b"{}", CONTENT_LENGTH=length)[0], expected)
        self.store.assert_not_called()

    def test_unrelated_path_and_method(self):
        self.assertEqual(self.request("GET", PATH_INFO="/")[0], 404)
        status, _, headers = self.request("DELETE")
        self.assertEqual(status, 405)
        self.assertEqual(headers["Allow"], "GET, POST")
        self.store.assert_not_called()

    def test_db_failure_returns_retry_not_success(self):
        self.store.side_effect = RuntimeError("private customer data")
        status, body, _ = self.request(raw=payload(message()))
        self.assertEqual(status, 503)
        self.assertNotIn(b"private", body)
