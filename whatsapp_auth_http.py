"""Unregistered text RPC. No approved remote origins or deployment factory."""
import base64
import http.client
import json
import re
import threading
import time
import uuid

_LOCAL = "http://127.0.0.1:54321"
_APPROVED = frozenset()  # exact (origin, subject) pairs


def _claims(token):
    _, payload, _ = token.split(".")
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


class AuthRPC:
    def __init__(self, origin, subject, key, email, password):
        try:
            local = origin == _LOCAL
            if not local and (not re.fullmatch(r"https://[a-z]{20}\.supabase\.co", origin)
                              or (origin, subject) not in _APPROVED):
                raise ValueError
            if str(uuid.UUID(subject)) != subject or not email or not password:
                raise ValueError
            if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", key):
                if not local or _claims(key)["role"] != "anon":
                    raise ValueError
        except Exception:
            raise ValueError("Invalid intake configuration") from None
        self._origin, self._subject, self._key = origin, subject, key
        self._login = dict(email=email, password=password)
        self._session = None
        self._lock = threading.Lock()

    def _http(self, path, data=None, token=None):
        # Fresh direct connections, no redirects, proxies, cookies or debug traces.
        c = (http.client.HTTPConnection("127.0.0.1", 54321, timeout=5)
             if self._origin == _LOCAL else
             http.client.HTTPSConnection(self._origin[8:], timeout=5))
        try:
            headers = {"apikey": self._key, "Content-Type": "application/json"}
            if token:
                headers["Authorization"] = "Bearer " + token
            if path.startswith("/rest/"):
                headers.update({"Accept-Profile": "aq_api", "Content-Profile": "aq_api"})
            c.request("GET" if data is None else "POST", path,
                      None if data is None else json.dumps(data).encode(), headers)
            response = c.getresponse()
            limit = 128 if path.startswith("/rest/") else 65536
            if response.status != 200:
                raise ValueError
            raw = response.read(limit + 1)
            if len(raw) > limit or response.length not in (0, None):
                raise ValueError
            return json.loads(raw)
        finally:
            c.close()

    def _renew(self):
        grant, body = ("password", self._login) if not self._session else (
            "refresh_token", {"refresh_token": self._session[1]})
        pair = self._http("/auth/v1/token?grant_type=" + grant, body)
        access, refresh = pair["access_token"], pair["refresh_token"]
        # Verify with GoTrue on the pinned origin before trusting any claims.
        user = self._http("/auth/v1/user", token=access)
        claims = _claims(access)
        if (user["id"] != self._subject or claims["sub"] != self._subject
                or claims["iss"] != self._origin + "/auth/v1"
                or claims["aud"] != "authenticated" or claims["role"] != "authenticated"
                or claims["is_anonymous"] is not False or type(claims["exp"]) is not int
                or claims["exp"] <= time.time() + 30 or not isinstance(refresh, str) or not refresh):
            raise ValueError
        self._session = access, refresh, claims["exp"]

    def __call__(self, params):
        # Never replay an ambiguous POST. Next signed delivery reauthenticates.
        with self._lock:
            try:
                if not self._session or self._session[2] <= time.time() + 30:
                    self._renew()
                result = self._http("/rest/v1/rpc/accept_text", params, self._session[0])
                if type(result) is not int or result != len(params["p_messages"]):
                    raise ValueError
                return result
            except Exception:
                self._session = None
        raise RuntimeError("Intake unavailable")
