import unittest
from unittest.mock import patch

from deployment_config import PRODUCTION_REF
from whatsapp_writer_config import reviewed_endpoint


class WriterGate(unittest.TestCase):
    def test_closed(self):
        for ref in ("a" * 20, PRODUCTION_REF):
            with self.assertRaises(ValueError):
                reviewed_endpoint(ref=ref, host=f"db.{ref}.supabase.co", sslmode="verify-full")

    def test_pinned(self):
        ref = "a" * 20
        host = f"db.{ref}.supabase.co"
        with patch("deployment_config.APPROVED_STAGING_REFS", {ref}):
            with self.assertRaises(ValueError):
                reviewed_endpoint(ref=ref, host=host, sslmode="verify-full")
            with patch("whatsapp_writer_config.WRITER_REFS", {ref}):
                for target, mode in [(host, "require"), (host, "verify-ca"), (host, "disable"),
                                     (host + ".invalid", "verify-full"), ("127.0.0.1", "verify-full")]:
                    with self.assertRaises(ValueError):
                        reviewed_endpoint(ref=ref, host=target, sslmode=mode)
                self.assertEqual(reviewed_endpoint(ref=ref, host=host, sslmode="verify-full")["port"], 5432)
