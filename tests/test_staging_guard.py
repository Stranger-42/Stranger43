import importlib.util
import unittest
from unittest.mock import patch
import deployment_config
from pathlib import Path

spec = importlib.util.spec_from_file_location("staging_smoke", Path(__file__).resolve().parents[1] / "scripts" / "staging_smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


class StagingGuardTests(unittest.TestCase):
    def setUp(self):
        self.ref = "abcdefghijklmnopqrst"
        allowlist = patch.object(deployment_config, "APPROVED_STAGING_REFS", frozenset({self.ref}))
        allowlist.start()
        self.addCleanup(allowlist.stop)
        self.env = {"AQABA_STAGING_REF": self.ref, "AQABA_STAGING_URL": f"https://{self.ref}.supabase.co",
                    "AQABA_STAGING_PUBLISHABLE_KEY": "sb_publishable_test_only",
                    "AQABA_STAGING_MANAGER_EMAIL": "test@example.invalid",
                    "AQABA_STAGING_MANAGER_PASSWORD": "test-only",
                    "AQABA_E2E_CONFIRM": f"write-test:{self.ref}"}

    def test_valid_configuration(self):
        self.assertEqual(smoke.staging_config(self.env)[0], self.env["AQABA_STAGING_URL"])

    def test_production_ref_always_rejected(self):
        ref = smoke.PRODUCTION_REF
        with self.assertRaises(ValueError):
            smoke.staging_config({**self.env, "AQABA_STAGING_REF": ref, "AQABA_STAGING_URL": f"https://{ref}.supabase.co", "AQABA_E2E_CONFIRM": f"write-test:{ref}"})

    def test_url_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            smoke.staging_config({**self.env, "AQABA_STAGING_URL": f"https://{smoke.PRODUCTION_REF}.supabase.co"})

    def test_confirmation_required(self):
        with self.assertRaises(ValueError):
            smoke.staging_config({**self.env, "AQABA_E2E_CONFIRM": ""})

    def test_secret_key_rejected(self):
        with self.assertRaises(ValueError):
            smoke.staging_config({**self.env, "AQABA_STAGING_PUBLISHABLE_KEY": "sb_secret_example"})

    def test_production_manager_rejected(self):
        with self.assertRaises(ValueError):
            smoke.staging_config({**self.env, "AQABA_STAGING_MANAGER_EMAIL": smoke.PRODUCTION_EMAIL})

    def test_unknown_staging_project_rejected_even_with_confirmation(self):
        unknown = "qrstabcdefghijklmnop"
        with self.assertRaises(ValueError):
            smoke.staging_config({**self.env, "AQABA_STAGING_REF": unknown,
                                  "AQABA_STAGING_URL": f"https://{unknown}.supabase.co",
                                  "AQABA_E2E_CONFIRM": f"write-test:{unknown}"})
