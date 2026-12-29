"""Offline worker for synthetic, already accepted inbox records only.

No URL input, network client, persistence, public output or webhook side effects.
Use one instance per isolated simulation. The caller owns retry scheduling.
"""
from dataclasses import dataclass, field
from hashlib import sha256
from threading import Lock
from typing import Callable, Iterable

from whatsapp_image import InvalidImage, validate_image
from whatsapp_audio import FixtureSpeech, InvalidAudio, MAX_INPUT, transcribe_fixture
from whatsapp_inbox import SAFE_ID, InboxMessage

LIMITS = {"image": 5 * 1024**2, "audio": MAX_INPUT}


@dataclass(frozen=True, repr=False)
class Source:
    account: str
    phone: str
    sender: str
    media_id: str


@dataclass(frozen=True, repr=False)
class Download:
    source: Source
    mime: str
    size: int
    digest: str
    chunks: Iterable[bytes]


@dataclass(frozen=True)
class PrivateMedia:
    mime: str
    data: bytes = field(repr=False)
    transcript: str = field(default="", repr=False)


class InvalidMedia(ValueError):
    pass


def _matches(kind, mime, data):
    # Container signatures only. Never treat these bytes as safe to publish.
    if kind == "image":
        if mime == "image/jpeg":
            return data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
        return (mime == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n")
                and data[12:16] == b"IHDR" and data.endswith(b"IEND\xaeB`\x82"))
    return (mime in ("audio/ogg", "audio/ogg; codecs=opus")
            and data.startswith(b"OggS\x00\x02") and len(data) >= 47
            and data[26] == 1 and data[27] == 19 and data[28:36] == b"OpusHead")


def _read(source, kind, item):
    if (item.source != source or type(item.size) is not int
            or not 0 < item.size <= LIMITS[kind]):
        raise InvalidMedia
    data = bytearray()
    for chunk in item.chunks:
        if not isinstance(chunk, bytes) or not chunk or len(data) + len(chunk) > item.size:
            raise InvalidMedia
        data.extend(chunk)
    if (len(data) != item.size or sha256(data).hexdigest() != item.digest
            or not _matches(kind, item.mime, data)):
        raise InvalidMedia
    return bytes(data)


class OfflineWorker:
    def __init__(self, account: str, phone: str, fetch: Callable[[Source], Download],
                 transcribe: FixtureSpeech | None = None):
        self._scope = account, phone
        self._fetch = fetch
        self._transcribe = transcribe
        self._saved = {}
        self._lock = Lock()

    def process(self, msg: InboxMessage):
        if (msg.account_id, msg.phone_number_id) != self._scope:
            return "rejected"
        if msg.kind == "text":
            return "skipped"
        if msg.kind not in LIMITS or not SAFE_ID.fullmatch(msg.media_id):
            return "rejected"
        source = Source(*self._scope, msg.sender_id, msg.media_id)
        with self._lock:
            if source in self._saved:
                return "duplicate" if self._saved[source][0] == msg.kind else "rejected"
            try:
                item = self._fetch(source)
                data = _read(source, msg.kind, item)
                if msg.kind == "image":
                    validate_image(data, item.mime)
                transcript = ""
                if msg.needs_transcription:
                    transcript = transcribe_fixture(data, item.mime, self._transcribe)
                    if not isinstance(transcript, str) or not transcript.strip() or len(transcript) > 4096:
                        return "retry"
                self._saved[source] = (msg.kind, PrivateMedia(item.mime, data, transcript))
            except (InvalidMedia, InvalidAudio, InvalidImage):
                return "rejected"
            except Exception:
                # Never expose provider exception text, identifiers or payloads.
                return "retry"
            return "saved"
