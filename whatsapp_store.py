"""Staging-only Supabase RPC persistence for the private WhatsApp webhook.

No production connection; no publishing, media fetch or outbound WhatsApp.
Keep the secret key ONLY in a server-side secret store; never in Streamlit.
"""
import json
import re
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request

from deployment_config import approved_project
from whatsapp_inbox import InboxMessage

RPC_PATH = "/rest/v1/rpc/store_whatsapp_intake"
MAX_RESPONSE = 128


class IntakeStorageError(RuntimeError):
    """Generic, deliberately redacted storage failure."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _records(batch):
    if not isinstance(batch, tuple) or not 1 <= len(batch) <= 1000:
        raise IntakeStorageError("Invalid intake batch.")
    records = []
    for msg in batch:
        if not isinstance(msg, InboxMessage):
            raise IntakeStorageError("Invalid intake record.")
        records.append({
            "account_id": msg.account_id, "phone_number_id": msg.phone_number_id,
            "message_id": msg.message_id, "sender_id": msg.sender_id,
            "kind": msg.kind, "timestamp": msg.timestamp,
            "text": msg.text, "media_id": msg.media_id,
        })
    return records


def create_store_batch(rpc):
    """Inject a trusted RPC transport; success requires exact acknowledged count."""
    if not callable(rpc):
        raise ValueError("RPC transport required.")

    def store_batch(batch):
        records = _records(batch)
        try:
            result = rpc({"p_messages": records})
        except Exception:
            raise IntakeStorageError("Intake storage failed.") from None
        if type(result) is not int or result != len(records):
            raise IntakeStorageError("Intake storage was not confirmed.")

    return store_batch


def create_staging_store(project_ref, url, key, *, confirmation):
    """Create an HTTPS RPC writer only for an explicitly reviewed staging ref."""
    if not isinstance(project_ref, str):
        raise ValueError("An approved staging project reference is required.")
    approved_project("staging", project_ref)
    expected_url = f"https://{project_ref}.supabase.co"
    if url not in (expected_url, expected_url + "/") or confirmation != f"intake-staging:{project_ref}":
        raise ValueError("Explicit staging URL and confirmation required.")
    if not isinstance(key, str) or not re.fullmatch(r"sb_secret_[A-Za-z0-9_-]+", key):
        raise ValueError("A staging server secret key is required.")
    opener = build_opener(ProxyHandler({}), _NoRedirect())

    def rpc(args):
        raw = json.dumps(args, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = Request(expected_url + RPC_PATH, data=raw, method="POST",
                          headers={"apikey": key, "Content-Type": "application/json",
                                   "Accept": "application/json", "User-Agent": "Aqaba-Intake/1.0"})
        # The default opener verifies TLS. No redirects (avoids leaking the key).
        with opener.open(request, timeout=15) as response:
            if response.status != 200:
                raise IntakeStorageError("Intake storage failed.")
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise IntakeStorageError("Intake storage response invalid.")
            return json.loads(body)

    return create_store_batch(rpc)


# Independently reviewed complete tuples. Never populate from environment.
APPROVED_TEXT_ROUTES = frozenset()


def create_staging_application(get):
    """Server-only text ingress. Startup must fail before serving a wrong route."""
    from whatsapp_inbox import WebhookConfig
    from whatsapp_webhook_wsgi import PATH, create_application, https_only
    ref = get("AQABA_STAGING_REF")
    if not isinstance(ref, str):
        raise ValueError("Text staging disabled")
    approved_project("staging", ref)
    account, phone = get("META_WHATSAPP_ACCOUNT_ID"), get("META_WHATSAPP_PHONE_ID")
    callback = get("META_WEBHOOK_URL")
    host = next((h for r,h,a,p in APPROVED_TEXT_ROUTES
                 if (r,a,p)==(ref,account,phone) and callback == f"https://{h}{PATH}"), None)
    if (not host or get("META_MODE") != "staging-text"
            or get("META_TEXT_CONFIRM") != f"text-only:{ref}:{host}:{account}:{phone}"):
        raise ValueError("Text staging disabled")
    config = WebhookConfig(account, phone, get("META_APP_SECRET"), get("META_VERIFY_TOKEN"))
    if config.app_secret == config.verify_token:
        raise ValueError("Separate credentials required")
    store = create_staging_store(ref, get("AQABA_STAGING_URL"),
                                 get("AQABA_STAGING_INTAKE_SECRET_KEY"),
                                 confirmation=get("AQABA_STAGING_INTAKE_CONFIRM"))
    return https_only(create_application(config, store, text_only=True), host)
