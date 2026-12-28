import base64
import json
import unittest
from unittest.mock import patch
import deployment_config as config

STAGING = "abcdefghijklmnopqrst"
OTHER = "qrstabcdefghijklmnop"
PRODUCTION = config.PRODUCTION_REF


def settings(mode, ref):
    return {
        "AQABA_ENVIRONMENT": mode,
        "AQABA_PROJECT_REF": ref,
        "SUPABASE_URL": f"https://{ref}.supabase.co",
        "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test_only",
    }


def fake_jwt(role, ref):
    payload = base64.urlsafe_b64encode(json.dumps({"role": role, "ref": ref}).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.staging = settings("staging", STAGING)
        self.production = {**settings("production", PRODUCTION),
                           "AQABA_PRODUCTION_CONFIRM": f"production:{PRODUCTION}"}

    def test_no_staging_project_approved_yet(self):
        with patch.object(config, "APPROVED_STAGING_REFS", frozenset()):
            with self.assertRaises(ValueError):
                config.validate_deployment(self.staging.get)

    def test_valid_approved_staging(self):
        with patch.object(config, "APPROVED_STAGING_REFS", frozenset({STAGING})):
            self.assertEqual(config.validate_deployment(self.staging.get).ref, STAGING)

    def test_unknown_or_production_staging_ref_rejected(self):
        with patch.object(config, "APPROVED_STAGING_REFS", frozenset({STAGING, PRODUCTION})):
            for ref in (OTHER, PRODUCTION):
                with self.subTest(ref=ref), self.assertRaises(ValueError):
                    config.validate_deployment(settings("staging", ref).get)

    def test_staging_no_fallback_to_production(self):
        with patch.object(config, "APPROVED_STAGING_REFS", frozenset({STAGING})):
            for url in ("", f"https://{PRODUCTION}.supabase.co", "https://example.invalid",
                        f"https://{STAGING}.supabase.co.evil.invalid", f"https://{STAGING}.supabase.co?foo=bar"):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    config.validate_deployment({**self.staging, "SUPABASE_URL": url}.get)

    def test_explicit_environment_required(self):
        for mode in ("", "preview", "dev"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                config.validate_deployment({**self.production, "AQABA_ENVIRONMENT": mode}.get)

    def test_explicit_production_opt_in_required(self):
        self.assertEqual(config.validate_deployment(self.production.get).ref, PRODUCTION)
        with self.assertRaises(ValueError):
            config.validate_deployment({**self.production, "AQABA_PRODUCTION_CONFIRM": ""}.get)
        with self.assertRaises(ValueError):
            config.validate_deployment({**settings("production", OTHER), "AQABA_PRODUCTION_CONFIRM": f"production:{OTHER}"}.get)

    def test_missing_url_blocks_production(self):
        with self.assertRaises(ValueError):
            config.validate_deployment({**self.production, "SUPABASE_URL": ""}.get)

    def test_secret_and_service_tokens_rejected(self):
        for key in ("", "sb_secret_example", fake_jwt("service_role", PRODUCTION),
                    fake_jwt("anon", OTHER), "bad", "header.@@.signature"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                config.validate_deployment({**self.production, "SUPABASE_PUBLISHABLE_KEY": key}.get)

    def test_legacy_anon_key_supported_and_not_displayed(self):
        jwt = fake_jwt("anon", PRODUCTION)
        deployment = config.validate_deployment({**self.production, "SUPABASE_PUBLISHABLE_KEY": "",
                                                 "SUPABASE_ANON_KEY": jwt}.get)
        self.assertEqual(deployment.key, jwt)
        self.assertNotIn(jwt, repr(deployment))
