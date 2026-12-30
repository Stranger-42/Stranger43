import hashlib
import os
import unittest
from unittest.mock import Mock, patch

import whatsapp_writer_tls as tls


class WriterTLSTests(unittest.TestCase):
    def test_closed_and_isolated(self):
        ref = "a" * 20
        ca = b"synthetic root"
        params = dict(ref=ref, ca=ca, password="a" * 64)
        with self.assertRaises(ValueError):
            tls.staging_factory(**params)
        with patch("whatsapp_writer_config.TEXT_STAGING_REFS", {ref}):
            with self.assertRaises(tls.WriterUnavailable):
                tls.staging_factory(**params)
            with patch.object(tls, "_ROOTS", {ref: hashlib.sha256(ca).hexdigest()}):
                for bad in (dict(ca=b"other"), dict(password="postgres://fixture"),
                            dict(password="sb_secret_" + "a"*40)):
                    with self.assertRaises(tls.WriterUnavailable):
                        tls.staging_factory(**(params | bad))
                connect = tls.staging_factory(**params)
        with patch.dict(os.environ, {}, clear=True), patch.object(tls, "_open") as opening:
            for name in ("PGSERVICE", "PGHOSTADDR", "PGPASSFILE", "PGOPTIONS",
                         "DATABASE_URL", "DATABASE_DSN", "SSLKEYLOGFILE"):
                with patch.dict(os.environ, {name: "fixture"}), self.assertRaises(tls.WriterUnavailable):
                    connect()
            opening.assert_not_called()
            opening.side_effect = lambda *_: tls._Lease(Mock())
            first, second = connect(), connect()
            self.assertEqual(opening.call_args.args[0], {
                "host": f"db.{ref}.supabase.co", "port": 5432,
                "sslmode": "verify-full", "gssencmode": "disable"})
            try:
                with self.assertRaises(tls.WriterUnavailable):
                    connect()
            finally:
                first.close()
                first.close()
                second.close()
            opening.side_effect = RuntimeError("private fixture")
            for _ in range(3):
                with self.assertRaises(tls.WriterUnavailable) as caught:
                    connect()
                self.assertIsNone(caught.exception.__context__)
            self.assertEqual(opening.call_count, 5)
