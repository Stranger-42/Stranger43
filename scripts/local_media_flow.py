"""Synthetic CI adapter. Called only by the disposable local Supabase harness."""
from hashlib import sha256
from uuid import uuid4, UUID
from concurrent.futures import ThreadPoolExecutor
import subprocess
from base64 import b64decode

from staging_smoke import PNG, require

from whatsapp_media import Download, Source, _read

OGG = b64decode(
    "T2dnUwACAAAAAAAAAAAu9taRAAAAAG0+J9QBE09wdXNIZWFkAQE4AYC7AAAAAABPZ2dTAAAAAAAAAAAAAC721pEBAAAA"
    "/LokrQE9T3B1c1RhZ3MMAAAATGF2ZjYxLjcuMTAzAQAAAB0AAABlbmNvZGVyPUxhdmM2MS4xOS4xMDEgbGlib3B1"
    "c09nZ1MABPgEAAAAAAAALvbWkQIAAAAUN8WtAgMD+P/++P/+")


BUCKET = "wa-private-media"
RPC = "/rest/v1/rpc/wa_media_step"


def step(api, mid, action, **args):
    status, result = api.call("POST", RPC, {"p_message": mid, "p_action": action, **args})
    require(status == 200, f"Media step {action} failed ({status})")
    return result


class SyntheticWorker:
    def __init__(self, api, fetch, read, upload, transcribe=None, scope=("100", "200")):
        self.api, self.fetch, self.read, self.upload = api, fetch, read, upload
        self.transcribe, self.scope = transcribe, scope

    def run(self, mid):
        job = step(self.api, mid, "claim")
        if job["status"] != "working":
            return job["status"]
        lease = job["lease"]
        try:
            source = Source(job["account"], job["phone"], job["sender"], job["media"])
            require((source.account, source.phone) == self.scope, "Wrong scope")
            path, digest, mime = job["key"], job["sha256"], job["mime"]
            data = self.read(path) if path else None
            if data is None:
                require(not job["settling"], "Verification only")
                item = self.fetch(source)
                data = _read(source, job["kind"], item)
                digest, mime = item.digest, item.mime.split(";")[0]
                transcript = None
                if job["kind"] == "audio" and not job["transcribed"]:
                    transcript = self.transcribe(data, mime)
                    require(isinstance(transcript, str) and transcript.strip() and len(transcript) <= 4096,
                            "Invalid transcription")
                path = step(self.api, mid, "prepare", p_lease=lease, p_digest=digest,
                            p_mime=mime, p_transcript=transcript)["key"]
                self.upload(path, data, mime)
                data = self.read(path)
            require(data is not None, "Missing object")
            _read(source, job["kind"], Download(source, mime, len(data), digest, (data,)))
            return step(self.api, mid, "complete", p_lease=lease, p_digest=digest)["status"]
        except Exception:
            return step(self.api, mid, "fail", p_lease=lease)["status"]


def exercise_media(anon, server, sessions, item, container):
    def source(media, kind="image", text="", **extra):
        msg = {**item, "message_id": "wamid." + uuid4().hex, "kind": kind, "media_id": media, "text": text, **extra}
        status, count = server.call("POST", "/rest/v1/rpc/store_whatsapp_intake", {"p_messages": [msg]})
        require(status == 200 and count == 1, f"Media intake failed ({status})")
        status, rows = sessions["active"].rest("GET", "whatsapp_messages",
            {"select": "id", "wa_message_id": "eq." + msg["message_id"]})
        require(status == 200 and len(rows) == 1, "Missing source")
        return rows[0]["id"]

    media = uuid4().hex
    mid, replay = source(media, text="١٠٠ م²، وصف صورة خاص"), source(media)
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

    def fetch(src):
        downloads.append(True)
        return Download(src, "image/png", len(PNG), sha256(PNG).hexdigest(), (PNG,))

    def upload(key, data, mime):
        code, _ = server.call("POST", endpoint + key, data, binary=True, mime=mime)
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

    def fixture_sql(sql):
        require(container.startswith("supabase_db_aqaba-ci-"), "Isolated stack required")
        subprocess.run(["docker", "exec", "-i", container, "psql", "-X", "-U", "postgres",
                        "-d", "postgres", "-v", "ON_ERROR_STOP=1"], input=sql, text=True, check=True)

    race = source(uuid4().hex)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: step(server, race, "claim"), range(2)))
    require(sorted(j["status"] for j in claims) == ["busy", "working"], "Claim race")
    old = next(j["lease"] for j in claims if j["status"] == "working")
    fixture_sql(f"""update private.wa_media_jobs set deadline=clock_timestamp()-interval '1 second'
                    where original_id='{UUID(race)}' and lease='{UUID(old)}';""")
    fresh = step(server, race, "claim")
    require(fresh["attempt"] == 2 and fresh["lease"] != old, "Expired lease not replaced")
    for action in ("fail", "prepare", "complete"):
        code, _ = server.call("POST", RPC, {"p_message": race, "p_action": action, "p_lease": old,
                                          "p_mime": "image/png", "p_digest": sha256(PNG).hexdigest()})
        require(code == 400, f"Expired lease mutation ({code})")
    step(server, race, "fail", p_lease=fresh["lease"])
    require(run(race) == "pending", "Third upload not staged")
    counts = len(downloads), len(uploads)
    require(run(race) == "complete" and run(race) == "duplicate", "Last upload not reconciled")
    require(counts == (len(downloads), len(uploads)), "Fourth transfer")
    print("PASS: claim race, expired lease fencing and final upload reconciliation", flush=True)

    audio = source(uuid4().hex, "audio")
    calls = []
    def speech(data, mime):
        require(data == OGG and mime == "audio/ogg", "Invalid speech input")
        calls.append(True)
        if len(calls) == 1:
            raise TimeoutError("Interrupted mock")
        return "42000 JOD، تفريغ خاص"

    def voice(src):
        return Download(src, "audio/ogg", len(OGG), sha256(OGG).hexdigest(), (OGG,))

    def run_audio():
        return SyntheticWorker(server, voice, read, upload, speech).run(audio)

    require([run_audio() for _ in range(4)] == ["pending", "pending", "complete", "duplicate"],
            "Audio recovery failed")
    require(len(calls) == 2, "Transcribed twice after checkpoint")
    fixture_sql(f"""do $$ begin
      if not exists(select 1 from private.wa_media_jobs where original_id='{UUID(audio)}'
          and state='complete' and transcript='42000 JOD، تفريغ خاص') then
        raise exception 'Private transcript not saved';
      end if;
    end $$;""")
    for api in users:
        status, rows = api.rest("GET", "whatsapp_messages", {"select": "*", "id": "eq." + audio})
        require(status in (401, 403) or (status == 200 and "42000 JOD، تفريغ خاص" not in str(rows)),
                "Transcript leaked")
        status, _ = api.call("GET", endpoint + uploads[-1], raw_response=True)
        require(status in (400, 401, 403, 404), "Audio leaked")
    print("PASS: interrupted mock speech, verified private Ogg and protected transcript", flush=True)

    from whatsapp_review import selected_preview
    manager = sessions["active"]
    text_id = source("", "text", "شقة للبيع في الكرامة، ملاحظة خاصة")
    ids = [text_id, mid, audio]

    def request(api, selected, confirmed=True):
        return api.call("POST", "/rest/v1/rpc/preview_wa_audio",
                        {"p_messages": selected, "p_confirmed": confirmed})

    for api in (anon, sessions["ordinary"], sessions["inactive"], server):
        code, _ = request(api, ids)
        require(code in (401, 403, 404), f"Unauthorized transcript read ({code})")
    for selected in ([], [audio, audio], [mid, replay], [failed], [str(uuid4())],
                     [audio, source("", "text", sender_id="0000000002")],
                     [audio, source("", "text", account_id="999")],
                     [audio, source("", "text", phone_number_id="999")]):
        require(request(manager, selected)[0] == 400, "Invalid group was accepted")
    require(request(manager, ids, False)[0] == 400, "Group confirmation bypassed")

    def load(selected):
        code, lines = request(manager, selected)
        require(code == 200 and lines == ["42000 JOD، تفريغ خاص"], f"Invalid private response ({code})")
        return lines

    code, rows = manager.rest("GET", "whatsapp_messages", {
        "select": "id,source_account_id,source_phone_number_id,sender_phone,message_text,source_kind,processing_status,property_id",
        "id": "in.(" + ",".join(ids) + ")"})
    require(code == 200 and len(rows) == 3 and "تفريغ خاص" not in str(rows), "Inbox changed")
    result, operation, _ = selected_preview(rows, manager=True, confirmed=True, load=load)
    require((result.price_jod, result.area_sqm, result.neighborhood, result.property_type, operation)
            == (42000, 100, "الكرامة", "apartment", "بيع"), "Suggestions did not combine three sources")
    print("PASS: selected transcript authorization, scope, completion and three-source preview", flush=True)

    # Independently typed public data. No suggestion object or source copied.
    draft = {"p_message_id": text_id, "p_title": "شقة مراجعة في العقبة", "p_property_type": "apartment",
             "p_transaction_type": "sale", "p_neighborhood": "الكرامة", "p_price_jod": 42000,
             "p_area_sqm": 100, "p_description": "وصف معتمد", "p_owner_name": "مالك خاص",
             "p_owner_phone": "0000000003", "p_permission_confirmed": False}
    create = "/rest/v1/rpc/create_whatsapp_draft"
    require(manager.call("POST", create, draft)[0] == 400, "Consent bypassed")
    draft["p_permission_confirmed"] = True
    code, pid = manager.call("POST", create, draft)
    require(code == 200 and isinstance(pid, str), f"Manual draft failed ({code})")
    require(request(manager, ids)[0] == 400, "Resolved source accepted")
    query = {"id": "eq." + pid, "select": "*"}
    code, pending = manager.rest("GET", "properties", query)
    require(code == 200 and pending[0]["status"] == "pending", "Draft not pending")
    require(anon.rest("GET", "published_properties", query) == (200, []), "Premature publication")
    code, _ = manager.rest("PATCH", "properties", {"id": "eq." + pid, "status": "eq.pending"},
                           {"status": "approved"}, prefer="return=minimal")
    require(code in (200, 204), "Manager approval failed")
    code, public = anon.rest("GET", "published_properties", query)
    require(code == 200 and len(public) == 1 and public[0]["description"] == "وصف معتمد"
            and public[0]["status"] == "approved" and not any(marker in str(public) for marker in
            ("تفريغ خاص", "وصف صورة خاص", "ملاحظة خاصة", "مالك خاص", "0000000003", "wa-private-media",
             "sender_phone", "owner_contact_phone", "transcript", *ids, *uploads)), "Private source leak")
    print("PASS: manual consent, pending isolation, approved public fields only", flush=True)
