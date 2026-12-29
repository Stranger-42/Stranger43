"""One bounded review-copy attempt. No scheduler, live adapter, or credentials."""
from hashlib import sha256
import re
from uuid import UUID

from whatsapp_image import MAX_BYTES, review_copy, validate_image


def _digest(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise ValueError
    return sha256(data).hexdigest()


class ReviewImageWorker:
    """Trusted adapters supply fenced DB steps, bounded reads and create-only writes."""

    def __init__(self, step, read_original, read_copy, create_copy):
        self.step = step
        self.read_original = read_original
        self.read_copy = read_copy
        self.create_copy = create_copy

    def run(self, request_id):
        lease = None
        try:
            rid = str(UUID(request_id))
            job = self.step(rid, "claim")
            state = job["state"]
            if state != "working":
                return state if state in ("busy","cancelled","complete","exhausted") else "blocked"
            lease = str(UUID(job["lease"]))
            mime, path, source = job["mime"], job["path"], job["source"]
            suffix = {"image/png":"png", "image/jpeg":"jpg"}[mime]
            listing = UUID(job["listing"])
            if (not re.fullmatch(f"incoming/{listing}/[a-f0-9]{{32}}[.]{suffix}",path)
                    or not re.fullmatch(r"v1/[a-f0-9-]{36}/[a-f0-9]{64}",source)
                    or source.split("/")[-1] != job["sha"]):
                raise ValueError
            expected = job["expected"]
            if job["object"] is None:
                if job["settling"]:
                    raise ValueError
                raw, actual = self.read_original(source)
                if actual != mime or _digest(raw) != job["sha"]:
                    raise ValueError
                output = review_copy(raw,mime)
                digest = _digest(output)
                if expected is not None and digest != expected:
                    raise ValueError
                expected = digest
                if self.step(rid,"prepare",lease,expected)["state"] != "prepared":
                    raise ValueError
                self.create_copy(path,output,mime)
            # After an uncertain upload, only the previously committed digest
            # can authorize reuse. Never overwrite or delete an existing object.
            if not expected:
                raise ValueError
            proof = self.step(rid,"inspect",lease,expected)
            if proof["state"] != "inspect":
                raise ValueError
            obj = str(UUID(proof["object"]))
            if job["object"] and obj != job["object"]:
                raise ValueError
            saved, actual = self.read_copy(path)
            if actual != mime or _digest(saved) != expected:
                raise ValueError
            validate_image(saved,mime)
            state = self.step(rid,"finish",lease,expected,obj)["state"]
            if state in ("complete","cancelled","stale"):
                return state
            raise ValueError
        except Exception:
            if lease:
                try:
                    state = self.step(rid,"fail",lease)["state"]
                    if state in ("cancelled","stale","complete","retry"):
                        return state
                except Exception:
                    pass
            return "unknown"
