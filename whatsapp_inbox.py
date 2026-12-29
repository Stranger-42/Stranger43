"""Private WhatsApp inbox boundary. No network, public listings, or outgoing messages.

Meta calls a HTTPS adapter which passes the original request body and signature to
this module. The adapter must persist each batch atomically with a unique
(account_id, phone_number_id, message_id) key before responding 200.
"""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re

MAX_BODY_BYTES = 1_048_576
MAX_MESSAGES = 1000
SUPPORTED_TYPES = frozenset({"text", "image", "audio"})
SAFE_ID = re.compile(r"[A-Za-z0-9_.:=+-]{1,512}")


@dataclass(frozen=True)
class InboxMessage:
    account_id: str
    phone_number_id: str
    message_id: str
    sender_id: str = field(repr=False)
    kind: str
    timestamp: int
    text: str = field(default="", repr=False)
    media_id: str = field(default="", repr=False)

    @property
    def dedup_key(self):
        return (self.account_id, self.phone_number_id, self.message_id)

    @property
    def needs_transcription(self):
        return self.kind == "audio"


@dataclass(frozen=True)
class WebhookResponse:
    status: int
    body: str


@dataclass(frozen=True)
class WebhookConfig:
    account_id: str
    phone_number_id: str
    app_secret: str = field(repr=False)
    verify_token: str = field(repr=False)

    def __post_init__(self):
        if (not isinstance(self.account_id, str) or not self.account_id.isascii() or not self.account_id.isdigit()
                or not isinstance(self.phone_number_id, str) or not self.phone_number_id.isascii()
                or not self.phone_number_id.isdigit() or not isinstance(self.app_secret, str)
                or not self.app_secret or not isinstance(self.verify_token, str) or not self.verify_token):
            raise ValueError("Explicit WhatsApp account, business number and secrets are required.")


def verify_handshake(query, config):
    mode = query.get("hub.mode")
    token = query.get("hub.verify_token")
    challenge = query.get("hub.challenge")
    if (mode == "subscribe" and isinstance(token, str) and isinstance(challenge, str)
            and re.fullmatch(r"[0-9]{1,128}", challenge)
            and hmac.compare_digest(token.encode(), config.verify_token.encode())):
        return WebhookResponse(200, challenge)
    return WebhookResponse(403, "Forbidden")


def signature_valid(raw, signature, app_secret):
    if (not isinstance(raw, bytes) or len(raw) > MAX_BODY_BYTES or not isinstance(signature, str)
            or not re.fullmatch(r"sha256=[0-9a-fA-F]{64}", signature)
            or not isinstance(app_secret, str) or not app_secret):
        return False
    expected = hmac.new(app_secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature[7:].lower())


def _obj(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid object.")
    return value


def _array(value):
    if not isinstance(value, list):
        raise ValueError("Invalid array.")
    return value


def _id(value):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise ValueError("Invalid identifier.")
    return value


def _text(value, limit=4096):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError("Invalid message content.")
    return value


def _message(account, phone_id, raw):
    raw = _obj(raw)
    kind = raw.get("type")
    if kind not in SUPPORTED_TYPES:
        return None
    message_id = _id(raw.get("id"))
    sender = _id(raw.get("from") or raw.get("from_user_id"))
    timestamp = raw.get("timestamp")
    if not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{1,12}", timestamp):
        raise ValueError("Invalid timestamp.")
    content = _obj(raw.get(kind))
    text = _text(content.get("body")) if kind == "text" else _text(content.get("caption", ""))
    media_id = "" if kind == "text" else _id(content.get("id"))
    return InboxMessage(account, phone_id, message_id, sender, kind, int(timestamp), text, media_id)


def parse_inbox(raw, config):
    """Validate an authenticated payload; preserve only private intake fields."""
    root = _obj(json.loads(raw))
    if root.get("object") != "whatsapp_business_account":
        raise ValueError("Unexpected event object.")
    seen = {}
    count = 0
    for entry in _array(root.get("entry")):
        entry = _obj(entry)
        if entry.get("id") != config.account_id:
            raise PermissionError("Unexpected WhatsApp business account.")
        for change in _array(entry.get("changes")):
            change = _obj(change)
            if change.get("field") != "messages":
                continue
            value = _obj(change.get("value"))
            metadata = _obj(value.get("metadata"))
            if value.get("messaging_product") != "whatsapp" or metadata.get("phone_number_id") != config.phone_number_id:
                raise PermissionError("Unexpected WhatsApp business number.")
            # Delivery status updates are not property submissions.
            for item in _array(value.get("messages", [])):
                count += 1
                if count > MAX_MESSAGES:
                    raise ValueError("Message batch exceeds configured limit.")
                msg = _message(config.account_id, config.phone_number_id, item)
                if msg:
                    previous = seen.setdefault(msg.dedup_key, msg)
                    if previous != msg:
                        raise ValueError("Conflicting duplicate message.")
    return tuple(seen.values())


def receive_webhook(raw, signature, config, store_batch, *, text_only=False):
    """Return 200 only after durable, idempotent persistence.

    store_batch receives a tuple of InboxMessage objects. The production adapter
    must commit the batch transaction with unique dedup_key, never publish any
    listing here, and raise on failed storage so the provider can retry.
    """
    if not isinstance(raw, bytes):
        return WebhookResponse(400, "Bad request")
    if len(raw) > MAX_BODY_BYTES:
        return WebhookResponse(413, "Payload too large")
    if not signature_valid(raw, signature, config.app_secret):
        return WebhookResponse(403, "Forbidden")
    try:
        batch = parse_inbox(raw, config)
    except PermissionError:
        return WebhookResponse(403, "Forbidden")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return WebhookResponse(400, "Bad request")
    if text_only and any(msg.kind != "text" for msg in batch):
        return WebhookResponse(400, "Unsupported batch")
    if batch:
        try:
            store_batch(batch)
        except Exception:
            # Do not include exception text, sender identifiers or message data.
            return WebhookResponse(503, "Retry later")
    return WebhookResponse(200, "OK")
