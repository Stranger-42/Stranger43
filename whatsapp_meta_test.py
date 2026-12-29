"""Server-only synthetic callback and media factory. No environment auto-load."""
from whatsapp_cloud_media import CloudMediaFixture, ScriptedHTTP
from whatsapp_inbox import WebhookConfig
from whatsapp_webhook_wsgi import PATH, create_application

HOST = "callback.invalid"
CALLBACK = "https://" + HOST + PATH


class MetaTestConnector:
    """Explicit fixture pins. Never infer test ownership from client input."""
    def __init__(self, settings, *, app_secret, verify_token, store_batch):
        if settings != {
            "META_MODE": "isolated-fixture",
            "META_WHATSAPP_ACCOUNT_ID": "123456",
            "META_WHATSAPP_PHONE_ID": "987654",
            "META_GRAPH_VERSION": "v1.0",
            "META_WEBHOOK_URL": CALLBACK,
        } or app_secret == verify_token:
            raise ValueError("Test connector disabled")
        self._config = WebhookConfig(settings["META_WHATSAPP_ACCOUNT_ID"],
                                     settings["META_WHATSAPP_PHONE_ID"], app_secret, verify_token)
        self._version = settings["META_GRAPH_VERSION"]
        self._app = create_application(self._config, store_batch)

    def __call__(self, environ, start_response):
        # Scheme must come from trusted server config, never forwarded headers.
        if (environ.get("wsgi.url_scheme") != "https" or environ.get("HTTP_HOST") != HOST
                or any(k == "HTTP_FORWARDED" or k.startswith("HTTP_X_FORWARDED_") for k in environ)
                or environ.get("SCRIPT_NAME") or environ.get("HTTP_TRANSFER_ENCODING")
                or (environ.get("REQUEST_METHOD") == "POST" and
                    (environ.get("QUERY_STRING") or environ.get("HTTP_CONTENT_ENCODING")
                     or environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json"))):
            start_response("403 Forbidden", [("Cache-Control", "no-store"), ("Content-Length", "0")])
            return [b""]
        return self._app(environ, start_response)

    def media(self, accepted_record, transport):
        if type(transport) is not ScriptedHTTP:
            raise ValueError("Only synthetic HTTP allowed")
        return CloudMediaFixture(accepted_record, account=self._config.account_id,
                                 phone=self._config.phone_number_id, version=self._version,
                                 transport=transport)
