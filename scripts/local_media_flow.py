"""Synthetic CI adapter. Called only by the disposable local Supabase harness."""
from hashlib import sha256
from uuid import uuid4

from staging_smoke import PNG, require

BUCKET = "wa-private-media"
RPC = "/rest/v1/rpc/wa_media_step"


def step(api, mid, action, **args):
    status, result = api.call("POST", RPC, {"p_message": mid, "p_action": action, **args})
    require(status == 200, f"Media step {action} failed ({status})")
    return result


class SyntheticWorker:
    def __init__(self, api, fetch, read, upload):
        self.api, self.fetch, self.read, self.upload = api, fetch, read, upload

    def run(self, mid):
        job = step(self.api, mid, "claim")
        if job["status"] != "working":
            return job["status"]
        lease = job["lease"]
        try:
            path, digest = job["key"], job["sha256"]
            data = self.read(path) if path else None
            if data is None:
                data = self.fetch()
                digest = sha256(data).hexdigest()
                path = step(self.api, mid, "prepare", p_lease=lease, p_digest=digest)["key"]
                self.upload(path, data)
                data = self.read(path)
            require(data is not None and sha256(data).hexdigest() == digest, "Object mismatch")
            return step(self.api, mid, "complete", p_lease=lease, p_digest=digest)["status"]
        except Exception:
            return step(self.api, mid, "fail", p_lease=lease)["status"]


def exercise_media(anon, server, sessions, item):
    def source(media):
        msg = {**item, "message_id": "wamid." + uuid4().hex, "kind": "image", "media_id": media}
        status, count = server.call("POST", "/rest/v1/rpc/store_whatsapp_intake", {"p_messages": [msg]})
        require(status == 200 and count == 1, f"Media intake failed ({status})")
        status, rows = sessions["active"].rest("GET", "whatsapp_messages",
            {"select": "id", "wa_message_id": "eq." + msg["message_id"]})
        require(status == 200 and len(rows) == 1, "Missing source")
        return rows[0]["id"]

    media = uuid4().hex
    mid, replay = source(media), source(media)
    users = (anon, *sessions.values())
    for api in users:
        status, _ = api.call("POST", RPC, {"p_message": mid, "p_action": "claim"})
        require(status in (401, 403, 404), f"Unexpected media RPC access ({status})")
        status, _ = api.rest("GET", "wa_media_jobs", {"select": "*"})
        require(status in (401, 403, 404), "Private jobs exposed")

    endpoint = "/storage/v1/object/" + BUCKET + "/"
    downloads, uploads = [], []

    def read(key):
        code, data = server.call("GET", endpoint + key, raw_response=True)
        if code in (400, 404):
            return None
        require(code == 200, f"Storage read failed ({code})")
        return data

    def fetch():
        downloads.append(True)
        return PNG

    def upload(key, data):
        code, _ = server.call("POST", endpoint + key, data, binary=True)
        require(code in (200, 201), f"Private upload failed ({code})")
        uploads.append(key)
        raise TimeoutError("Simulated lost acknowledgement")

    def run(message):
        return SyntheticWorker(server, fetch, read, upload).run(message)

    require(run(mid) == "pending" and len(uploads) == 1, "Upload recovery not staged")
    require(run(replay) == "complete" and run(mid) == "duplicate", "Restart replay failed")
    require(len(downloads) == len(uploads) == 1, "Repeated media transfer")
    key = uploads[0]
    require(key.endswith("/" + sha256(PNG).hexdigest()) and media not in key, "Invalid path")
    for api in users:
        status, _ = api.call("GET", endpoint + key, raw_response=True)
        require(status in (400, 401, 403, 404), "Object leaked")
        status, _ = api.call("POST", "/storage/v1/object/sign/" + BUCKET + "/" + key, {"expiresIn": 30})
        require(status in (400, 401, 403, 404), "Signing leaked")
        status, _ = api.call("POST", endpoint + uuid4().hex, PNG, binary=True)
        require(status in (400, 401, 403, 404), "Unauthorized upload")
    status, _ = anon.call("GET", "/storage/v1/object/public/" + BUCKET + "/" + key, raw_response=True)
    require(status in (400, 401, 403, 404), "Public download available")

    failed = source(uuid4().hex)
    for attempt in range(1, 4):
        job = step(server, failed, "claim")
        require(job["attempt"] == attempt and step(server, failed, "claim")["status"] == "busy", "Lease failed")
        for action, token in (("complete", job["lease"]), ("fail", str(uuid4()))):
            code, _ = server.call("POST", RPC, {"p_message": failed, "p_action": action, "p_lease": token})
            require(code >= 400, "Invalid state transition accepted")
        step(server, failed, "fail", p_lease=job["lease"])
    require(step(server, failed, "claim")["status"] == "failed", "Attempt limit bypassed")
    print("PASS: private media REST, Storage, lease, retry ceiling and restart reconciliation", flush=True)
