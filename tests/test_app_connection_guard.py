"""Exercise the real App.py connection function without launching Streamlit."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import deployment_config as config

STAGING = "abcdefghijklmnopqrst"


class Session(dict):
    __getattr__ = dict.__getitem__
    __setattr__ = dict.__setitem__


class AppConnectionTests(unittest.TestCase):
    def function(self, settings, state):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "App.py").read_text(encoding="utf-8"))
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "client_for_session")
        create_client = Mock()
        namespace = {"Client": object, "secret": settings.get, "validate_deployment": config.validate_deployment,
                     "st": SimpleNamespace(session_state=state), "create_client": create_client}
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<app-connection>", "exec"), namespace)
        return namespace["client_for_session"], create_client

    def test_invalid_or_missing_settings_never_create_client(self):
        for settings in ({}, {"SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test_only"},
                         {"AQABA_ENVIRONMENT": "staging", "AQABA_PROJECT_REF": STAGING,
                          "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test_only",
                          "SUPABASE_URL": f"https://{config.PRODUCTION_REF}.supabase.co"}):
            with patch.object(config, "APPROVED_STAGING_REFS", frozenset({STAGING})):
                fn, connect = self.function(settings, Session())
                self.assertIsNone(fn())
                connect.assert_not_called()

    def test_switching_project_clears_old_authentication(self):
        state = Session(deployment_identity=("production", config.PRODUCTION_REF), access_token="old", refresh_token="old",
                        user_id="old-user", user_email="old@example.invalid", bootstrap_saved=True)
        settings = {"AQABA_ENVIRONMENT": "staging", "AQABA_PROJECT_REF": STAGING,
                    "SUPABASE_URL": f"https://{STAGING}.supabase.co", "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test_only"}
        with patch.object(config, "APPROVED_STAGING_REFS", frozenset({STAGING})):
            fn, connect = self.function(settings, state)
            fn()
            connect.assert_called_once_with(settings["SUPABASE_URL"], settings["SUPABASE_PUBLISHABLE_KEY"])
            self.assertEqual(state, {"deployment_identity": ("staging", STAGING)})
