from hashlib import sha256
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from local_media_flow import PNG, SyntheticWorker


class RestartTests(TestCase):
    def test_storage_failure_recover_and_skip_completed(self):
        digest = sha256(PNG).hexdigest()
        lease = dict(status="working", lease="private", key=None, sha256=None)
        prepared = dict(lease, key="opaque", sha256=digest)
        api, fetch, read, upload = Mock(), Mock(return_value=PNG), Mock(return_value=PNG), Mock()
        api.call.side_effect = [(200, row) for row in (
            lease, prepared, {"status": "pending"}, prepared, {"status": "complete"}, {"status": "duplicate"})]
        upload.side_effect = TimeoutError()
        for expected in ("pending", "complete", "duplicate"):
            self.assertEqual(SyntheticWorker(api, fetch, read, upload).run("msg"), expected)
        fetch.assert_called_once()
        upload.assert_called_once_with("opaque", PNG)
        read.assert_called_once_with("opaque")

    def test_wrong_object_is_never_overwritten(self):
        api, fetch, upload = Mock(), Mock(), Mock()
        api.call.side_effect = [(200, dict(status="working", lease="private", key="opaque",
                                          sha256=sha256(PNG).hexdigest())), (200, dict(status="failed"))]
        self.assertEqual(SyntheticWorker(api, fetch, lambda _: b"wrong", upload).run("msg"), "failed")
        self.assertEqual(api.call.call_args.args[2]["p_action"], "fail")
        fetch.assert_not_called()
        upload.assert_not_called()
