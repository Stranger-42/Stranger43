from hashlib import sha256
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from test_whatsapp_media import PNG
from whatsapp_image_worker import ReviewImageWorker


class ImageWorkerTests(TestCase):
    def setUp(self):
        self.rid, pid = str(uuid4()), str(uuid4())
        digest = sha256(PNG).hexdigest()
        self.job = dict(state="working", lease=str(uuid4()), listing=pid, mime="image/png",
                        source=f"v1/{uuid4()}/{digest}",sha=digest,object=None,
                        path=f"incoming/{pid}/{uuid4().hex}.png",expected=None,settling=False)
        self.source = Mock(return_value=(PNG,"image/png"))
        self.saved = Mock()
        self.upload = Mock()
        self.step = Mock(side_effect=self.transition)
        self.worker = ReviewImageWorker(self.step,self.source,self.saved,self.upload)

    def transition(self, rid, action, *args):
        return {"claim":self.job,"prepare":{"state":"prepared"},"fail":{"state":"retry"},
                "inspect":{"state":"inspect","object":self.job["object"]},
                "finish":{"state":"complete"}}[action]

    def test_bad_source_or_path_never_uploaded(self):
        for pair in [(PNG,"image/jpeg"),(PNG+b"x","image/png")]:
            self.source.return_value = pair
            self.assertEqual(self.worker.run(self.rid),"retry")
        self.job["path"] = "../private"
        self.assertEqual(self.worker.run(self.rid),"retry")
        self.assertEqual(self.source.call_count,2)
        self.upload.assert_not_called()

    def test_recovery_rejects_untrusted_object_without_overwrite(self):
        self.job.update(object=str(uuid4()),settling=True)
        self.assertEqual(self.worker.run(self.rid),"retry")
        self.job["expected"]=sha256(PNG).hexdigest()
        for pair in [(PNG,"image/jpeg"),(PNG+b"x","image/png")]:
            self.saved.return_value=pair
            self.assertEqual(self.worker.run(self.rid),"retry")
        self.assertNotIn("finish",[c.args[1] for c in self.step.call_args_list])
        self.saved.return_value=(PNG,"image/png")
        with patch("whatsapp_image_worker.review_copy") as render:
            self.assertEqual(self.worker.run(self.rid),"complete")
            render.assert_not_called()
        self.upload.assert_not_called()
        self.source.assert_not_called()

    def test_no_io_for_nonworking_states(self):
        for state in ("busy","exhausted","cancelled","complete"):
            self.job["state"]=state
            self.assertEqual(self.worker.run(self.rid),state)
        self.upload.assert_not_called()
        self.source.assert_not_called()
        self.saved.assert_not_called()

    def test_final_reconciliation_cannot_upload_or_leak_errors(self):
        self.job["settling"]=True
        self.assertEqual(self.worker.run(self.rid),"retry")
        self.source.assert_not_called()
        self.job["settling"]=False
        self.source.side_effect=TimeoutError("sensitive")
        self.assertEqual(self.worker.run(self.rid),"retry")
        self.upload.assert_not_called()
