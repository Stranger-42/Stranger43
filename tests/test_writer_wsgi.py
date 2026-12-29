from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch

import whatsapp_writer_wsgi as gateway
from test_whatsapp_inbox import CONFIG, message, payload, signature

REF = "a" * 20
HOST = "writer.invalid"
ROUTE = (REF, HOST, CONFIG.account_id, CONFIG.phone_number_id, "ci_intake")
ARGS = dict(ref=REF, callback=f"https://{HOST}{gateway.PATH}", config=CONFIG, schema="ci_intake")


@contextmanager
def reviewed(connect):
    with patch("deployment_config.APPROVED_STAGING_REFS", {REF}), \
            patch("whatsapp_writer_config.WRITER_REFS", {REF}), \
            patch.object(gateway, "_FACTORIES", {ROUTE: connect}):
        yield


def post(app, raw, **changes):
    env = {"wsgi.input": BytesIO(raw), "wsgi.url_scheme": "https", "HTTP_HOST": HOST,
           "PATH_INFO": gateway.PATH, "REQUEST_METHOD": "POST", "CONTENT_TYPE": "application/json",
           "CONTENT_LENGTH": str(len(raw)), "HTTP_X_HUB_SIGNATURE_256": signature(raw)}
    statuses = []
    response = app(env | changes, lambda status, headers: statuses.append(int(status[:3])))
    return statuses[0], b"".join(response)


class WriterGatewayTests(TestCase):
    def test_closed(self):
        with self.assertRaises(ValueError):
            gateway.writer_application(**ARGS)
        with reviewed(None), self.assertRaises(ValueError):
            gateway.writer_application(**ARGS)
        with reviewed(Mock()):
            for change in (dict(ref="b"*20), dict(schema="public"), dict(callback="http://"+HOST+gateway.PATH),
                           dict(callback=ARGS["callback"]+"/"), dict(config=replace(CONFIG, account_id="1")),
                           dict(config=replace(CONFIG, phone_number_id="2")),
                           dict(config=replace(CONFIG, app_secret="sb_secret_fixture"))):
                with self.assertRaises(ValueError):
                    gateway.writer_application(**(ARGS | change))
            with patch.object(gateway, "_FACTORIES", {}), self.assertRaises(ValueError):
                gateway.writer_application(**ARGS)

    @patch("whatsapp_store.create_staging_store", side_effect=AssertionError)
    def test_ingress(self, legacy):
        connect = Mock()
        with reviewed(connect):
            app = gateway.writer_application(**ARGS)
        raw = payload(message())
        for change in ({"wsgi.url_scheme": "http"}, dict(HTTP_HOST="other.invalid"),
                       dict(HTTP_X_FORWARDED_PROTO="https"), dict(HTTP_X_HUB_SIGNATURE_256="invalid")):
            self.assertEqual(post(app, raw, **change)[0], 403)
        for body in (payload(message(), phone="2"), payload(message(), account="1")):
            self.assertEqual(post(app, body)[0], 403)
        for kind in ("image", "audio"):
            self.assertEqual(post(app, payload(message(), message(kind, 2)))[0], 400)
        connect.assert_not_called()
        db = connect.return_value
        db.autocommit = False
        db.cursor.return_value.fetchall.return_value = [(1,)]
        self.assertEqual(post(app, raw)[0], 200)
        db.commit.assert_called_once_with()
        db.commit.side_effect = RuntimeError("private")
        self.assertEqual(post(app, raw), (503, b"Retry later"))
        db.rollback.assert_called_once_with()
        legacy.assert_not_called()
