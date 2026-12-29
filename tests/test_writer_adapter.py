from dataclasses import replace
import json
import unittest
from unittest.mock import Mock, call

from test_whatsapp_inbox import CONFIG, message, payload, signature
from whatsapp_inbox import InboxMessage, receive_webhook
from whatsapp_store import IntakeStorageError
from whatsapp_writer_adapter import isolated_text_store

MSG = InboxMessage("1", "2", "fixture", "synthetic", "text", 1, "عقار ' %s", "")


class WriterAdapterTests(unittest.TestCase):
    def setUp(self):
        self.connect = Mock()
        self.db = self.connect.return_value
        self.db.autocommit = False
        self.cursor = self.db.cursor.return_value
        self.cursor.fetchall.return_value = [(1,)]
        self.store = isolated_text_store(connect=self.connect)

    def test_bound_and_committed(self):
        self.store((MSG,))
        self.connect.assert_called_once_with()
        sql, args = self.cursor.execute.call_args.args
        self.assertEqual(sql, "SELECT ci_intake.store_whatsapp_intake(%s::jsonb)")
        self.assertEqual(json.loads(args[0])[0]["text"], MSG.text)
        self.assertEqual(self.db.mock_calls[-3:], [call.cursor().close(), call.commit(), call.close()])

    def test_wrong_result_rolled_back(self):
        for rows in ([], [(True,)], [(0,)], [(2,)], [(1,), (1,)], [("1",)], [(1, 1)]):
            self.db.reset_mock()
            self.cursor.fetchall.return_value = rows
            with self.assertRaises(IntakeStorageError):
                self.store((MSG,))
            self.db.commit.assert_not_called()
            self.assertEqual(self.db.mock_calls[-2:], [call.rollback(), call.close()])

    def test_webhook_commit_failure(self):
        raw = payload(message())
        self.assertEqual(receive_webhook(raw, signature(raw), CONFIG, self.store).status, 200)
        self.db.commit.side_effect = RuntimeError("private fixture")
        self.assertEqual(receive_webhook(raw, signature(raw), CONFIG, self.store).status, 503)
        self.assertEqual(self.db.mock_calls[-2:], [call.rollback(), call.close()])

    def test_closed(self):
        with self.assertRaises(IntakeStorageError):
            self.store((replace(MSG, kind="audio"),))
        self.connect.assert_not_called()
        self.db.autocommit = True
        with self.assertRaises(IntakeStorageError):
            self.store((MSG,))
        self.db.cursor.assert_not_called()
        self.db.autocommit = False
        self.cursor.execute.side_effect = RuntimeError("private fixture")
        self.db.rollback.side_effect = RuntimeError("private fixture")
        with self.assertRaisesRegex(IntakeStorageError, "^Intake storage failed.$"):
            self.store((MSG,))
        self.assertEqual(self.db.mock_calls[-3:], [call.cursor().close(), call.rollback(), call.close()])
