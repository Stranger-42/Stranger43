import json
import unittest
from unittest.mock import Mock, patch

import deployment_config as deployment
from whatsapp_inbox import InboxMessage
from whatsapp_store import create_store_batch, create_staging_store, create_staging_application, IntakeStorageError, RPC_PATH
from test_whatsapp_inbox import CONFIG, message, payload, signature
from whatsapp_inbox import receive_webhook

STAGING = "abcdefghijklmnopqrst"
URL = f"https://{STAGING}.supabase.co"
KEY = "sb_secret_fake_test_only"
MSG = InboxMessage("123456","987654","wamid.synthetic.1","synthetic-sender","text",1798466400,"عقار تجريبي","")


class StoreTests(unittest.TestCase):
    def test_exact_record_allowlist(self):
        rpc = Mock(return_value=1)
        create_store_batch(rpc)((MSG,))
        expected = {"p_messages":[{"account_id":"123456","phone_number_id":"987654",
                    "message_id":"wamid.synthetic.1","sender_id":"synthetic-sender",
                    "kind":"text","timestamp":1798466400,"text":"عقار تجريبي","media_id":""}]}
        rpc.assert_called_once_with(expected)

    def test_error_or_wrong_ack_never_success(self):
        for result in (0, 2, True, None, "1", {"count": 1}):
            with self.subTest(result=result), self.assertRaises(IntakeStorageError):
                create_store_batch(Mock(return_value=result))((MSG,))
        with self.assertRaisesRegex(IntakeStorageError, "^Intake storage failed.$"):
            create_store_batch(Mock(side_effect=RuntimeError("private message and credentials")))((MSG,))

    def test_receive_webhook_requires_storage_acknowledgment(self):
        raw = payload(message())
        rpc = Mock(return_value=1)
        self.assertEqual(receive_webhook(raw, signature(raw), CONFIG, create_store_batch(rpc)).status,200)
        rpc.return_value=0
        self.assertEqual(receive_webhook(raw, signature(raw), CONFIG, create_store_batch(rpc)).status,503)

    def test_staging_factory_fails_closed(self):
        production = deployment.PRODUCTION_REF
        with patch.object(deployment,"APPROVED_STAGING_REFS",frozenset({STAGING, production})), patch("whatsapp_store.build_opener") as opener:
            for ref,url,key,confirm in (
                (production,f"https://{production}.supabase.co",KEY,f"intake-staging:{production}"),
                (STAGING,f"https://{production}.supabase.co",KEY,f"intake-staging:{STAGING}"),
                (STAGING,URL,"sb_publishable_fake",f"intake-staging:{STAGING}"),
                (STAGING,URL,KEY,""),
                ("qrstabcdefghijklmnop","https://qrstabcdefghijklmnop.supabase.co",KEY,"intake-staging:qrstabcdefghijklmnop"),
            ):
                with self.subTest(ref=ref,url=url,confirm=confirm), self.assertRaises(ValueError):
                    create_staging_store(ref,url,key,confirmation=confirm)
            opener.assert_not_called()

    def test_request_pins_https_endpoint_and_uses_header_only(self):
        response = Mock(status=200)
        response.read.return_value=b"1"
        with patch.object(deployment,"APPROVED_STAGING_REFS",frozenset({STAGING})), patch("whatsapp_store.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value = response
            store = create_staging_store(STAGING,URL,KEY,confirmation=f"intake-staging:{STAGING}")
            store((MSG,))
            proxy, redirect = opener.call_args.args
            self.assertEqual(proxy.proxies, {})
            self.assertIsNone(redirect.redirect_request(None,None,307,"",{},"https://other.invalid"))
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url,URL+RPC_PATH)
            self.assertEqual(req.get_method(),"POST")
            self.assertEqual(req.get_header("Apikey"),KEY)
            self.assertIsNone(req.get_header("Authorization"))
            self.assertEqual(json.loads(req.data)["p_messages"][0]["message_id"], MSG.message_id)

    def test_oversized_response_is_not_acknowledged(self):
        response=Mock(status=200)
        response.read.return_value=b"1"*129
        with patch.object(deployment,"APPROVED_STAGING_REFS",frozenset({STAGING})), patch("whatsapp_store.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value=response
            with self.assertRaises(IntakeStorageError):
                create_staging_store(STAGING,URL,KEY,confirmation=f"intake-staging:{STAGING}")((MSG,))

    def test_application_factory_wires_verified_messages_to_storage(self):
        from io import BytesIO
        raw = payload(message())
        settings = {"META_MODE":"staging-text",
                    "META_TEXT_CONFIRM":f"text-only:{STAGING}:callback.invalid:123456:987654",
                    "META_WEBHOOK_URL":"https://callback.invalid/webhooks/whatsapp",
                    "META_WHATSAPP_ACCOUNT_ID": CONFIG.account_id,
                    "META_WHATSAPP_PHONE_ID": CONFIG.phone_number_id,
                    "META_APP_SECRET": CONFIG.app_secret,
                    "META_VERIFY_TOKEN": CONFIG.verify_token,
                    "AQABA_STAGING_REF": STAGING, "AQABA_STAGING_URL": URL,
                    "AQABA_STAGING_INTAKE_SECRET_KEY": KEY,
                    "AQABA_STAGING_INTAKE_CONFIRM": f"intake-staging:{STAGING}"}
        store = Mock()
        with patch.object(deployment,"APPROVED_STAGING_REFS",{STAGING}), patch(
                "whatsapp_store.APPROVED_TEXT_ROUTES",{(STAGING,"callback.invalid","123456","987654")}), patch(
                "whatsapp_store.create_staging_store", return_value=store):
            app = create_staging_application(settings.get)
            with self.assertRaises(ValueError):
                create_staging_application({**settings,"META_MODE":"live"}.get)
        start = Mock()
        base = {"wsgi.url_scheme":"https", "HTTP_HOST":"callback.invalid", "CONTENT_TYPE":"application/json"}
        for change in ({"HTTP_X_FORWARDED_HOST":"callback.invalid"}, {"HTTP_FORWARDED":"proto=https"},
                       {"wsgi.url_scheme":"http"}, {"HTTP_HOST":"other.invalid"}):
            app({**base, **change}, start)
            self.assertEqual(start.call_args.args[0], "403 Forbidden")
        store.assert_not_called()
        out = app({**base, "REQUEST_METHOD":"POST", "PATH_INFO":"/webhooks/whatsapp", "CONTENT_LENGTH":str(len(raw)),
                   "wsgi.input":BytesIO(raw), "HTTP_X_HUB_SIGNATURE_256":signature(raw)}, start)
        self.assertEqual(out,[b"OK"])
        self.assertEqual(start.call_args.args[0],"200 OK")
        self.assertEqual(store.call_args.args[0][0].kind,"text")
