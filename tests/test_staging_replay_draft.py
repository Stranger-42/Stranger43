"""Static safety checks on the local-only schema replay. No database calls."""
from pathlib import Path
import re
import unittest

FILE=Path(__file__).resolve().parents[1]/"supabase/changes/isolated_staging_replay_review.sql"

class ReplayDraftTests(unittest.TestCase):
    def test_requires_local_empty_supabase_and_explicit_opt_in(self):
        text=FILE.read_text(encoding="utf-8")
        guard=text.split("-- Replayed schema step")[0]
        self.assertIn("begin;",guard)
        self.assertTrue(text.rstrip().endswith("commit;"))
        self.assertIn("current_setting('aqaba.isolated_ci',true) is distinct from 'yes'",guard)
        self.assertIn("inet_client_addr() is not null",guard)
        self.assertIn("to_regclass('public.properties') is not null",guard)
        self.assertIn("to_regclass('auth.users') is null",guard)
        self.assertIn("to_regclass('storage.objects') is null",guard)
        self.assertIn("raise exception",guard)
        self.assertEqual(len(re.findall(r"^-- Replayed schema step ",text,re.M)),12)
        self.assertEqual(set(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",text)),{"admin-fixture@example.invalid"})
        self.assertNotIn(".supabase.co",text)
