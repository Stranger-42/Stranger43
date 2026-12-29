"""Synthetic CI adapter. Called only by the disposable local Supabase harness."""
from hashlib import sha256
from uuid import uuid4, UUID
from concurrent.futures import ThreadPoolExecutor
import subprocess
from base64 import b64decode

from staging_smoke import PNG, require, review_fixture

from local_webhook_flow import SCOPE
from local_image_copy import exercise_copy
from whatsapp_image import InvalidImage, validate_image
from whatsapp_audio import FixtureSpeech, transcribe_fixture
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
                if job["kind"] == "image":
                    validate_image(data, mime)
                transcript = None
                if job["kind"] == "audio" and not job["transcribed"]:
                    transcript = transcribe_fixture(data, mime, self.transcribe)
                    require(isinstance(transcript, str) and transcript.strip() and len(transcript) <= 4096,
                            "Invalid transcription")
                path = step(self.api, mid, "prepare", p_lease=lease, p_digest=digest,
                            p_mime=mime, p_transcript=transcript)["key"]
                self.upload(path, data, mime)
                data = self.read(path)
            require(data is not None, "Missing object")
            _read(source, job["kind"], Download(source, mime, len(data), digest, (data,)))
            if job["kind"] == "image":
                validate_image(data, mime)
            return step(self.api, mid, "complete", p_lease=lease, p_digest=digest)["status"]
        except Exception:
            return step(self.api, mid, "fail", p_lease=lease)["status"]


def exercise_media(anon, server, sessions, item, container, received, media):
    import zlib
    marker = b"tEXtComment\x00private-fixture"
    tagged = PNG[:33] + (len(marker)-4).to_bytes(4,"big") + marker + zlib.crc32(marker).to_bytes(4,"big") + PNG[33:]

    def source(media, kind="image", text="", **extra):
        msg = {**item, "message_id": "wamid." + uuid4().hex, "kind": kind, "media_id": media, "text": text, **extra}
        status, count = server.call("POST", "/rest/v1/rpc/store_whatsapp_intake", {"p_messages": [msg]})
        require(status == 200 and count == 1, f"Media intake failed ({status})")
        status, rows = sessions["active"].rest("GET", "whatsapp_messages",
            {"select": "id", "wa_message_id": "eq." + msg["message_id"]})
        require(status == 200 and len(rows) == 1, "Missing source")
        return rows[0]["id"]

    mid, replay = received["image"], source(media)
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
        return Download(src, "image/png", len(tagged), sha256(tagged).hexdigest(), (tagged,))

    def upload(key, data, mime):
        code, _ = server.call("POST", endpoint + key, data, binary=True, mime=mime)
        require(code in (200, 201), f"Private upload failed ({code})")
        uploads.append(key)
        raise TimeoutError("Simulated lost acknowledgement")

    def run(message):
        return SyntheticWorker(server, fetch, read, upload, scope=SCOPE).run(message)

    require(run(mid) == "pending" and len(uploads) == 1, "Upload recovery not staged")
    require(run(replay) == "complete" and run(mid) == "duplicate", "Restart replay failed")
    require(len(downloads) == len(uploads) == 1, "Repeated media transfer")
    key = uploads[0]
    require(key.endswith("/" + sha256(tagged).hexdigest()) and media not in key, "Invalid path")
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
    print("PASS: decoded private PNG before upload and recovery, private media REST, Storage, lease, retry ceiling and restart reconciliation", flush=True)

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

    audio = received["audio"]
    calls = []
    def speech(data, *, sample_rate, language):
        require(data == bytes(640) and sample_rate == 16000 and language == "ar", "Invalid speech input")
        calls.append(True)
        if len(calls) == 1:
            raise TimeoutError("Interrupted mock")
        return "42000 JOD، تفريغ خاص"

    def voice(src):
        return Download(src, "audio/ogg", len(OGG), sha256(OGG).hexdigest(), (OGG,))

    def run_audio():
        return SyntheticWorker(server, voice, read, upload, FixtureSpeech(speech), scope=SCOPE).run(audio)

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
    print("PASS: decoded 20ms Opus to 640 PCM bytes, interrupted mock speech, verified private Ogg and protected transcript", flush=True)

    from whatsapp_review import selected_preview
    manager = sessions["active"]
    text_id = received["text"]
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
    draft = {"p_messages": ids, "p_group_confirmed": True, "p_consent_kind": "written", "p_title": "شقة مراجعة في العقبة", "p_property_type": "apartment",
             "p_transaction_type": "sale", "p_neighborhood": "الكرامة", "p_price_jod": 42000,
             "p_area_sqm": 100, "p_description": "وصف معتمد", "p_owner_name": "مالك خاص",
             "p_owner_phone": "0000000003", "p_permission_confirmed": False}
    create = "/rest/v1/rpc/create_whatsapp_draft"
    require(manager.call("POST", create, draft)[0] == 400, "Consent bypassed")
    draft["p_permission_confirmed"] = True
    def submit(group, **changes):
        from staging_smoke import API
        client = API(manager.url, manager.key, manager.token)
        return client.call("POST", create, {**draft, "p_messages": group, **changes})

    for api in (anon, server, sessions["ordinary"], sessions["inactive"]):
        require(api.call("POST", create, draft)[0] in (401, 403, 404), "Unauthorized group")
        require(api.rest("GET", "whatsapp_draft_links", {"select": "*"})[0] in (401, 403, 404),
                "Private consent leaked")
    legacy = {k: v for k, v in draft.items() if k not in ("p_messages", "p_consent_kind", "p_group_confirmed")}
    require(manager.call("POST", create, {**legacy, "p_message_id": audio})[0] == 404, "Legacy RPC available")
    for change in ({"p_group_confirmed": False}, {"p_consent_kind": "unknown"}, {"p_price_jod": -1}):
        require(submit(ids, **change)[0] == 400, "Invalid metadata")
    for bad in ([mid, replay], [audio, failed], [mid, mid], [audio, source("", "text", sender_id="33")],
                [text_id, str(uuid4())], [], [str(uuid4()) for _ in range(21)]):
        require(submit(bad)[0] == 400, "Invalid sources accepted")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, [ids, ids[::-1]]))
    code, pid = results[0]
    require(code == 200 and isinstance(pid, str) and results[1] == results[0],
            f"Group replay failed {[x[0] for x in results]}")
    code, linked = manager.rest("GET", "whatsapp_messages", {
        "select": "processing_status,property_id", "id": "in.(" + ",".join(ids) + ")"})
    require(code == 200 and linked == [{"processing_status":"processed","property_id":pid}] * 3,
            "Incomplete source linkage")
    fixture_sql(f"""do $$ begin
      if (select count(*) from private.whatsapp_draft_links l join public.admin_users a
          on a.user_id=l.reviewed_by and a.active where l.property_id='{UUID(pid)}'
          and l.consent_kind='written' and l.created_at is not null) <> 3 then
        raise exception 'Missing private consent';
      end if;
    end $$;""")
    extra = source("", "text", "بيانات خاصة")
    for overlap in ([audio], [text_id, extra], ids + [extra], [replay, extra]):
        require(submit(overlap)[0] == 409, "Overlap or repeated media accepted")
    require(submit(ids, p_title="Changed")[0] == 409, "Changed request accepted")
    require(submit(ids, p_consent_kind="verbal")[0] == 409, "Consent overwritten")
    code, remaining = manager.rest("GET", "whatsapp_messages", {
        "select": "processing_status,property_id", "id": "eq." + extra})
    require(code == 200 and remaining == [{"processing_status":"received","property_id":None}],
            "Rollback failed")
    code, copies = manager.rest("GET", "properties", {"title":"eq." + draft["p_title"], "select":"id"})
    require(code == 200 and copies == [{"id":pid}], "Orphan draft after failed link")
    print("PASS: exact concurrent group replay, consent audit, overlap rejection and rollback", flush=True)
    require(request(manager, ids)[0] == 400, "Resolved source accepted")
    query = {"id": "eq." + pid, "select": "*"}
    code, pending = manager.rest("GET", "properties", query)
    require(code == 200 and pending[0]["status"] == "pending", "Draft not pending")
    require(anon.rest("GET", "published_properties", query) == (200, []), "Premature publication")
    exercise_copy(anon,server,sessions,container,pid,mid,replay,pending[0]["updated_at"],tagged,read)
    code, public = anon.rest("GET", "published_properties", query)
    require(code == 200 and len(public) == 1 and public[0]["description"] == "وصف معتمد"
            and public[0]["status"] == "approved" and not any(marker in str(public) for marker in
            ("تفريغ خاص", "وصف صورة خاص", "ملاحظة خاصة", "مالك خاص", "0000000003", "wa-private-media",
             "sender_phone", "owner_contact_phone", "transcript", *ids, *uploads)), "Private source leak")
    print("PASS: manual consent, pending isolation, approved public fields only", flush=True)

    # One shared source. The loser must leave its exclusive message untouched.
    left, center, right = [source("", "text", "اختبار التداخل") for _ in range(3)]
    groups = [[left, center], [center, right]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(submit, groups))
    require(sorted(x[0] for x in outcomes) == [200, 409], "Overlapping race did not serialize")
    winner = 0 if outcomes[0][0] == 200 else 1
    unused = right if winner == 0 else left
    require(request(manager, [unused]) == (200, []), "Losing source consumed")
    removed = outcomes[winner][1]
    code, _ = manager.rest("DELETE", "properties", {"id":"eq." + removed}, prefer="return=minimal")
    require(code in (200, 204), "Isolated draft removal failed")
    for group in (groups[winner], [center], [unused, center]):
        require(submit(group)[0] == 409, "Deleted draft recreated")
    require(request(manager, [unused]) == (200, []), "Tombstone consumed new source")
    print("PASS: concurrent partial overlap, untouched loser, permanent group tombstones", flush=True)

    # Independent direct rental and reviewed WhatsApp sale.
    rental = str(uuid4())
    direct = {"id": rental, "property_type":"villa", "transaction_type":"rent", "title":"فيلا للإيجار",
              "region":"العقبة", "neighborhood":"الكرامة", "price_jod":750, "area_sqm":280,
              "bedrooms":4, "bathrooms":3, "owner_contact_name":"مالك خاص",
              "owner_contact_phone":"0000000006", "address_private":"عنوان خاص"}
    require(anon.rest("POST", "properties", body=direct, prefer="return=minimal")[0] in (200,201,204),
            "Direct villa submission")
    buyer = {"buyer_name":"طلب خاص", "buyer_phone":"0000000009", "property_type":"villa",
             "transaction_type":"rent", "budget_max_jod":800}
    require(anon.rest("POST","buyer_requests",body=buyer,prefer="return=minimal")[0] in (200,201,204),
            "Villa buyer submission")
    villa_ids = [source("", "text", "فيلا للبيع في الكرامة"), source("", "text", "180000 JOD")]
    code, villa_rows = manager.rest("GET", "whatsapp_messages", {
        "select":"id,source_account_id,source_phone_number_id,sender_phone,message_text,source_kind,processing_status,property_id",
        "id":"in.(" + ",".join(villa_ids) + ")"})
    require(code == 200 and len(villa_rows)==2, "Missing villa group")
    def villa_preview(selected):
        status, lines = request(manager, selected)
        require(status == 200 and lines == [], "Villa selection failed")
        return lines
    suggestion, operation, _ = selected_preview(villa_rows, manager=True, confirmed=True, load=villa_preview)
    require((suggestion.property_type, operation, suggestion.price_jod) == ("villa", "بيع", 180000),
            "Villa preview misclassified")
    code, sale = submit(villa_ids, p_title="فيلا للبيع", p_property_type="villa", p_price_jod=180000)
    require(code == 200, f"WhatsApp villa rejected ({code})")
    def villas(kind):
        code, result = anon.rest("GET", "published_properties",
            {"property_type":"eq.villa", "transaction_type":"eq."+kind,"select":"*"})
        require(code == 200, "Villa filter failed")
        return result
    for api in (anon, sessions["inactive"], sessions["ordinary"]):
        for ident in (sale, rental):
            api.rest("PATCH", "properties", {"id":"eq."+ident}, {"status":"approved"}, prefer="return=minimal")
            code, result = api.rest("GET", "properties", {"id":"eq."+ident,"select":"owner_contact_phone"})
            require(code in (401,403) or (code==200 and result==[]), "Villa private record exposed")
    require(not villas("rent") and not villas("sale"), "Villa approval bypass")
    for ident, kind, price in ((sale,"sale",180000),(rental,"rent",750)):
        review_fixture(manager, ident)
        rows = villas(kind)
        require(len(rows)==1 and rows[0]["id"]==ident and rows[0]["price_jod"]==price
                and not any(k in str(rows) for k in ("owner_contact", "address_private", "مالك خاص",
                                                     "عنوان خاص", "0000000006", "0000000003", *villa_ids)),
                "Villa filtering or privacy failed")
    require(len(villas("sale"))==1 and villas("rent")[0]["bedrooms"]==4, "Villa data mixed")
    print("PASS: direct villa rental, WhatsApp sale group, buyer request, manager-only approval and private fields", flush=True)
