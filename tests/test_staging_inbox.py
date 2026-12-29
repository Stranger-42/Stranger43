import unittest
from unittest.mock import patch

from deployment_config import PRODUCTION_REF
from staging_inbox import install, digest, package


class InboxBootstrapTests(unittest.TestCase):
    @patch("staging_inbox.subprocess.run")
    def test_closed(self, run):
        for ref in (PRODUCTION_REF, "a"*20, "localhost"):
            with self.assertRaises(ValueError):
                install(ref, f"EMPTY-STAGING/{ref}/{digest()}")
        with patch("deployment_config.APPROVED_STAGING_REFS", {"a"*20}):
            with self.assertRaises(ValueError):
                install("a"*20, "EMPTY-STAGING")
        run.assert_not_called()

    def test_no_worker_or_reset(self):
        sql = package().lower()
        for word in ("truncate table", "drop ", "fixture", "wa_media_jobs", "publication_jobs"):
            self.assertNotIn(word, sql)
        self.assertEqual(sql.count("commit;"), 1)
