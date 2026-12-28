import hashlib
import hmac
import json
import unittest
from unittest.mock import Mock

from whatsapp_inbox import (
    MAX_BODY_BYTES, WebhookConfig, receive_webhook, verify_handshake,
)

CONFIG = WebhookConfig("123456", "987654", "fake-test-secret", "fake-verify-token")


def message(kind="text", number=1, **extra):
    content = {"body": "أرض للبيع في العقبة"} if kind == "text" else {"id": str(100 + number)}
    return {"type": kind, "id": f"wamid.synthetic.{number}", "from": "962700000000",
            "timestamp": "1798466400", kind: content, **extra}


def payload(*messages, account="123456", phone="987654", statuses=None):
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": phone}}
    if messages:
        value["messages"] = messages
    if statuses:
        value["statuses"] = statuses
    envelope = {"object": "whatsapp_business_account",
                "entry": [{"id": account, "changes": [{"field": "messages", "value": value}]}]}
    return json.dumps(envelope, ensure_ascii=False).encode("utf-8")


def signature(raw):
    return "sha256=" + hmac.new(CONFIG.app_secret.encode(), raw, hashlib.sha256).hexdigest()


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()

    def receive(self, raw):
        return receive_webhook(raw, signature(raw), CONFIG, self.store)

    def test_handshake_valid_and_invalid(self):
        base = {"hub.mode": "subscribe", "hub.verify_token": CONFIG.verify_token, "hub.challenge": "123"}
        self.assertEqual(verify_handshake(base, CONFIG).body, "123")
        self.assertEqual(verify_handshake({**base, "hub.verify_token": "wrong"}, CONFIG).status, 403)
        self.assertEqual(verify_handshake({**base, "hub.challenge": "<script>"}, CONFIG).status, 403)

    def test_signature_rejects_changed_or_unsigned_body_before_storage(self):
        raw = payload(message())
        for sig in (None, "", "sha256=bad", signature(raw + b" ")):
            self.assertEqual(receive_webhook(raw, sig, CONFIG, self.store).status, 403)
        self.store.assert_not_called()

    def test_receive_arabic_text_image_voice_as_private_intake(self):
        raw = payload(message(), message("image", 2), message("audio", 3))
        self.assertEqual(self.receive(raw).status, 200)
        batch = self.store.call_args.args[0]
        self.assertEqual([x.kind for x in batch], ["text", "image", "audio"])
        self.assertEqual(batch[0].text, "أرض للبيع في العقبة")
        self.assertEqual(batch[1].media_id, "102")
        self.assertTrue(batch[2].needs_transcription)
        self.assertFalse(hasattr(batch[0], "status"))
        self.assertNotIn("962700000000", repr(batch))

    def test_duplicate_same_message_in_batch(self):
        self.assertEqual(self.receive(payload(message(), message())).status, 200)
        self.assertEqual(len(self.store.call_args.args[0]), 1)

    def test_duplicate_conflicting_payload_fails(self):
        self.assertEqual(self.receive(payload(message(), message(text={"body": "changed"}))).status, 400)
        self.store.assert_not_called()

    def test_duplicate_delivery_uses_same_durable_key(self):
        raw = payload(message())
        accepted = {}
        def persist(batch):
            for item in batch:
                accepted.setdefault(item.dedup_key, item)
        self.store.side_effect = persist
        self.assertEqual(self.receive(raw).status, 200)
        self.assertEqual(self.receive(raw).status, 200)
        self.assertEqual(len(accepted), 1)

    def test_wrong_account_or_phone_rejected(self):
        for raw in (payload(message(), account="999"), payload(message(), phone="999")):
            self.assertEqual(self.receive(raw).status, 403)
        self.store.assert_not_called()

    def test_status_and_unsupported_messages_not_ingested(self):
        for raw in (payload(statuses=[{"id": "some-status"}]), payload(message("sticker"))):
            self.assertEqual(self.receive(raw).status, 200)
        self.store.assert_not_called()

    def test_bad_json_bad_message_or_huge_body_rejected(self):
        for raw in (b"{", payload(message(timestamp="not-a-time")), payload(message(text={"body": "x"*4097}))):
            self.assertEqual(self.receive(raw).status, 400)
        self.assertEqual(self.receive(b"x"*(MAX_BODY_BYTES+1)).status, 413)
        self.store.assert_not_called()

    def test_storage_failure_retriable_and_redacted(self):
        self.store.side_effect = RuntimeError("private sender data")
        out = self.receive(payload(message()))
        self.assertEqual(out.status, 503)
        self.assertNotIn("private", out.body)

    def test_missing_secrets_rejected(self):
        with self.assertRaises(ValueError):
            WebhookConfig("123", "456", "", "token")
