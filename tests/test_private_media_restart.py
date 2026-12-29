from hashlib import sha256
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from local_media_flow import PNG, SyntheticWorker, Source, Download

SOURCE = Source("100", "200", "private", "media")
JOB = dict(account="100", phone="200", sender="private", media="media", kind="image",
           status="working", lease="private", key=None, sha256=None, settling=False, mime="image/png")
ITEM = Download(SOURCE, "image/png", len(PNG), sha256(PNG).hexdigest(), (PNG,))


class RestartTests(TestCase):
    def test_storage_failure_recover_and_skip_completed(self):
        digest = sha256(PNG).hexdigest()
        lease = JOB
        prepared = dict(lease, key="opaque", sha256=digest)
        api, fetch, read, upload = Mock(), Mock(return_value=ITEM), Mock(return_value=PNG), Mock()
        api.call.side_effect = [(200, row) for row in (
            lease, prepared, {"status": "pending"}, prepared, {"status": "complete"}, {"status": "duplicate"})]
        upload.side_effect = TimeoutError()
        for expected in ("pending", "complete", "duplicate"):
            self.assertEqual(SyntheticWorker(api, fetch, read, upload).run("msg"), expected)
        fetch.assert_called_once()
        upload.assert_called_once_with("opaque", PNG, "image/png")
        read.assert_called_once_with("opaque")

    def test_wrong_object_is_never_overwritten(self):
        api, fetch, upload = Mock(), Mock(), Mock()
        api.call.side_effect = [(200, dict(JOB, key="opaque",
                                          sha256=sha256(PNG).hexdigest())), (200, dict(status="failed"))]
        self.assertEqual(SyntheticWorker(api, fetch, lambda _: b"wrong", upload).run("msg"), "failed")
        self.assertEqual(api.call.call_args.args[2]["p_action"], "fail")
        fetch.assert_not_called()
        upload.assert_not_called()

    def test_settlement_cannot_fetch_upload_or_convert(self):
        api, fetch, upload, speech = Mock(), Mock(), Mock(), Mock()
        api.call.side_effect = [(200, dict(JOB, settling=True, key="fixed", sha256=ITEM.digest)),
                                (200, dict(status="failed"))]
        worker = SyntheticWorker(api, fetch, lambda _: None, upload, speech)
        self.assertEqual(worker.run("msg"), "failed")
        for action in (fetch, upload, speech):
            action.assert_not_called()

    def test_provider_fields_validated_before_upload(self):
        from dataclasses import replace
        for item in (replace(ITEM, source=replace(SOURCE, sender="other")), replace(ITEM, size=1),
                     replace(ITEM, mime="audio/ogg"), replace(ITEM, digest="bad")):
            api, upload = Mock(), Mock()
            api.call.side_effect = [(200, JOB), (200, dict(status="pending"))]
            self.assertEqual(SyntheticWorker(api, lambda _: item, Mock(), upload).run("msg"), "pending")
            upload.assert_not_called()
            self.assertEqual(api.call.call_args.args[2]["p_action"], "fail")
