"""HTTPS adapter for the private WhatsApp inbox (WSGI).

Mount behind a TLS-terminating reverse proxy/server. Inject a durable database
transaction callback; never pass an in-memory callback in a live deployment.
This module never starts a public server by itself.
"""
from urllib.parse import parse_qs

from whatsapp_inbox import MAX_BODY_BYTES, WebhookResponse, receive_webhook, verify_handshake

PATH = "/webhooks/whatsapp"
REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 411: "Length Required", 413: "Payload Too Large",
           503: "Service Unavailable"}


def https_only(app, host):
    def guarded(environ, start_response):
        # Scheme must come from trusted server config, never forwarded headers.
        if (environ.get("wsgi.url_scheme") != "https" or environ.get("HTTP_HOST") != host
                or any(k == "HTTP_FORWARDED" or k.startswith("HTTP_X_FORWARDED_") for k in environ)
                or environ.get("SCRIPT_NAME") or environ.get("HTTP_TRANSFER_ENCODING")
                or (environ.get("REQUEST_METHOD") == "POST" and
                    (environ.get("QUERY_STRING") or environ.get("HTTP_CONTENT_ENCODING")
                     or environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json"))):
            start_response("403 Forbidden", [("Cache-Control", "no-store"), ("Content-Length", "0")])
            return [b""]
        return app(environ, start_response)
    return guarded


def create_application(config, store_batch, *, text_only=False):
    if not callable(store_batch):
        raise ValueError("A durable inbox persistence callback is required.")

    def application(environ, start_response):
        def output(response):
            body = response.body.encode("utf-8")
            headers = [("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(body))),
                       ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")]
            if response.status == 405:
                headers.append(("Allow", "GET, POST"))
            start_response(f"{response.status} {REASONS[response.status]}", headers)
            return [body]

        if environ.get("PATH_INFO") != PATH:
            return output(WebhookResponse(404, "Not found"))
        method = environ.get("REQUEST_METHOD")
        if method == "GET":
            raw_query = environ.get("QUERY_STRING", "")
            if len(raw_query) > 4096:
                return output(WebhookResponse(400, "Bad request"))
            try:
                fields = parse_qs(raw_query, keep_blank_values=True, max_num_fields=16)
                if text_only and (set(fields) != {"hub.mode","hub.verify_token","hub.challenge"}
                                  or len(raw_query.split("&")) != 3):
                    return output(WebhookResponse(400, "Bad request"))
                if any(len(values) != 1 for values in fields.values()):
                    return output(WebhookResponse(400, "Bad request"))
            except ValueError:
                return output(WebhookResponse(400, "Bad request"))
            return output(verify_handshake({k: v[0] for k, v in fields.items()}, config))
        if method != "POST":
            return output(WebhookResponse(405, "Method not allowed"))
        length_header = environ.get("CONTENT_LENGTH", "")
        if not length_header:
            return output(WebhookResponse(411, "Length required"))
        if not isinstance(length_header, str) or not length_header.isascii() or not length_header.isdigit() or len(length_header) > 10:
            return output(WebhookResponse(400, "Bad request"))
        length = int(length_header)
        if length > MAX_BODY_BYTES:
            return output(WebhookResponse(413, "Payload too large"))
        try:
            raw = environ["wsgi.input"].read(length)
        except (KeyError, OSError, AttributeError):
            return output(WebhookResponse(400, "Bad request"))
        if not isinstance(raw, bytes) or len(raw) != length:
            return output(WebhookResponse(400, "Bad request"))
        return output(receive_webhook(raw, environ.get("HTTP_X_HUB_SIGNATURE_256"), config, store_batch, text_only=text_only))

    return application
