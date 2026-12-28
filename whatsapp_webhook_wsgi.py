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


def create_application(config, store_batch):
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
        return output(receive_webhook(raw, environ.get("HTTP_X_HUB_SIGNATURE_256"), config, store_batch))

    return application
