"""Unregistered text ingress. Only reviewed code may bind a route to a factory."""
from types import MappingProxyType

from whatsapp_inbox import WebhookConfig
from whatsapp_webhook_wsgi import PATH, create_application, https_only
from whatsapp_writer_adapter import isolated_text_store
from whatsapp_writer_config import reviewed_endpoint

# No environment lookup, driver, service key or default transport.
_FACTORIES = MappingProxyType({})


def writer_application(*, ref, callback, config, schema):
    if (type(config) is not WebhookConfig or schema not in ("ci_intake", "aq_intake")
            or config.app_secret == config.verify_token
            or any(v.startswith("sb_secret_") for v in (config.app_secret, config.verify_token))):
        raise ValueError("Writer disabled")
    reviewed_endpoint(ref=ref, host=f"db.{ref}.supabase.co",
                      sslmode="verify-full", schema=schema)
    for (project, host, account, phone, namespace), connect in _FACTORIES.items():
        if (project == ref and namespace == schema and host and callable(connect)
                and callback == f"https://{host}{PATH}"
                and (account, phone) == (config.account_id, config.phone_number_id)):
            store = isolated_text_store(connect=connect, schema=schema)
            return https_only(create_application(config, store, text_only=True), host)
    raise ValueError("Writer disabled")
