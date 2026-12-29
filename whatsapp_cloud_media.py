"""Offline contract for an injected, non-networking WhatsApp transport.

Only scripted replies and a synthetic credential are supported. The reserved
.invalid host is a fixture, never a claim about a Meta download hostname.
"""
from dataclasses import dataclass
import re
from time import monotonic
from urllib.parse import parse_qsl, unquote, urlsplit

from whatsapp_media import Download, InvalidMedia, LIMITS, Source, _read

_FIXTURE_HOST = "wa-media.invalid"
_TYPES = {"image": ("image/png", "image/jpeg"), "audio": ("audio/ogg", "audio/ogg; codecs=opus")}
_ID = re.compile("[0-9]{1,128}")


@dataclass(frozen=True, repr=False)
class Reply:
    status: int
    metadata: dict | None = None
    chunks: tuple = ()
    content_type: str = ""
    redirected: bool = False


class ScriptedTransport:
    """No HTTP implementation. Requests retained only as redacted test assertions."""
    def __init__(self, replies):
        self._replies = iter(replies)
        self.calls = []

    def get(self, url, *, headers, follow_redirects):
        if follow_redirects or headers != {"Authorization": "Bearer synthetic-test-only"}:
            raise InvalidMedia
        parts = urlsplit(url)
        self.calls.append(("GET", parts.hostname, "bearer", follow_redirects))
        response = next(self._replies)
        if isinstance(response, Exception):
            raise response
        return response


class RetryLater(Exception):
    """The caller owns backoff and the durable three-attempt budget."""


def _safe_url(url):
    if (not isinstance(url, str) or len(url) > 4096 or not url.isascii()
            or re.search(r"[\x00-\x20\x7f\\#]", url)):
        return False
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc not in (_FIXTURE_HOST, _FIXTURE_HOST + ":443")
            or not parts.path.startswith("/") or parts.path.startswith("//")):
        return False
    decoded = unquote(url)
    if re.search(r"[\x00-\x1f\x7f\\]|synthetic-test-only|%[0-9a-f]{2}", decoded, re.I):
        return False
    return not any(key.lower() in {"access_token", "authorization", "token"}
                   for key, _ in parse_qsl(parts.query, keep_blank_values=True))


def _status(reply):
    if reply.redirected:
        raise InvalidMedia
    if reply.status == 429:
        raise RetryLater("rate_limited")
    if 500 <= reply.status <= 599:
        raise RetryLater("provider_unavailable")
    if reply.status == 404:
        raise InvalidMedia("not_found")
    if reply.status != 200:
        raise InvalidMedia("rejected")


class CloudMediaFixture:
    """Bind one trusted, already accepted inbox record to a worker fetch callback."""
    def __init__(self, record, *, account, phone, version, transport, clock=monotonic):
        if (type(transport) is not ScriptedTransport or record.kind not in _TYPES
                or (record.account_id, record.phone_number_id) != (account, phone)
                or not all(isinstance(v, str) and _ID.fullmatch(v)
                           for v in (account, phone, record.sender_id, record.media_id))
                or not re.fullmatch(r"v[0-9]{1,3}\.[0-9]{1,2}", version)):
            raise InvalidMedia("invalid_source")
        self._source = Source(account, phone, record.sender_id, record.media_id)
        self._kind, self._client, self._clock = record.kind, transport, clock
        self._endpoint = (f"https://graph.facebook.com/{version}/{record.media_id}"
                          f"?phone_number_id={phone}")

    def _get(self, url):
        return self._client.get(url, headers={"Authorization": "Bearer synthetic-test-only"},
                                follow_redirects=False)

    def __call__(self, source):
        # Never propagate provider exceptions containing headers or signed URLs.
        try:
            if source != self._source:
                raise InvalidMedia
            return self._download()
        except RetryLater as exc:
            reason = str(exc)
            failure = RetryLater(reason if reason in ("rate_limited", "provider_unavailable", "expired")
                                 else "temporary_failure")
        except (TimeoutError, ConnectionError):
            failure = RetryLater("temporary_failure")
        except Exception as exc:
            failure = InvalidMedia("not_found" if isinstance(exc, InvalidMedia)
                                   and exc.args == ("not_found",) else "rejected")
        raise failure

    def _download(self):
        for attempt in range(2):
            started = self._clock()
            reply = self._get(self._endpoint)
            _status(reply)
            meta = reply.metadata
            size, mime, digest = meta["file_size"], meta["mime_type"], meta["sha256"]
            if isinstance(size, str) and re.fullmatch("[1-9][0-9]{0,7}", size):
                size = int(size)
            if (meta["id"] != self._source.media_id or meta["messaging_product"] != "whatsapp"
                    or type(size) is not int or not 0 < size <= LIMITS[self._kind]
                    or mime not in _TYPES[self._kind] or not re.fullmatch("[a-fA-F0-9]{64}", digest)
                    or not _safe_url(meta["url"])):
                raise InvalidMedia
            if self._clock() - started >= 300:
                if attempt == 0:
                    continue
                raise RetryLater("expired")
            body = self._get(meta["url"])
            if body.status == 404 and not body.redirected and attempt == 0:
                continue
            _status(body)
            if body.content_type != mime:
                raise InvalidMedia
            item = Download(self._source, mime, size, digest.lower(), body.chunks)
            data = _read(self._source, self._kind, item)
            return Download(self._source, mime, size, item.digest, (data,))
