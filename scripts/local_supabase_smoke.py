"""GitHub-hosted disposable Supabase integration test (never a remote target)."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import uuid

from staging_smoke import API, exercise, require
from local_review_flow import exercise_review, exercise_freeze
from local_media_flow import exercise_media
from local_webhook_flow import exercise_webhook, SCOPE
from local_notice_flow import exercise_notices


def claim_role(key):
    try:
        payload = key.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["role"]
    except (IndexError, ValueError, KeyError):
        return None


def local_config():
    require(os.environ.get("GITHUB_ACTIONS") == "true", "GitHub Actions required.")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    require(re.fullmatch(r"[0-9]+", run_id) and re.fullmatch(r"[0-9]+", attempt), "Missing runner identity.")
    project = f"aqaba-ci-{run_id}-{attempt}"
    require(os.environ.get("AQABA_LOCAL_E2E") == project, "Explicit local test confirmation required.")
    container = f"supabase_db_{project}"
    actual = subprocess.check_output(["docker", "inspect", "--format", "{{.Name}}", container], text=True).strip()
    require(actual == "/" + container, "Unexpected local database container.")
    config = json.loads(Path(sys.argv[1]).read_text())
    require(config.get("API_URL") in ("http://127.0.0.1:54321", "http://localhost:54321"), "Local API URL required.")
    anon, service = config.get("ANON_KEY", ""), config.get("SERVICE_ROLE_KEY", "")
    require(claim_role(anon) == "anon" and claim_role(service) == "service_role", "Expected locally generated test JWTs.")
    # Never allow proxy routing for loopback requests.
    for name in list(os.environ):
        if name.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(name)
    return "http://127.0.0.1:54321", anon, service, container


def run():
    url, anon_key, service_key, container = local_config()
    anon = API(url, anon_key, anon_key)
    server = API(url, service_key, service_key)
    # The local Auth server creates confirmed, disposable users. No real email is sent.
    accounts = {}
    for role in ("active", "inactive", "ordinary"):
        email = f"{role}-{uuid.uuid4().hex}@example.com"
        password = secrets.token_urlsafe(24)
        status, user = server.call("POST", "/auth/v1/admin/users",
            {"email": email, "password": password, "email_confirm": True})
        require(status in (200, 201) and user and user.get("id"), f"Local Auth fixture creation failed: {role} ({status})")
        uid = str(uuid.UUID(user["id"]))
        accounts[role] = (email, password, uid)
    active, inactive = accounts["active"][2], accounts["inactive"][2]
    sql = f"insert into public.admin_users(user_id, active) values ('{active}', true), ('{inactive}', false);"
    subprocess.run(["docker", "exec", "-i", container, "psql", "-X", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1"],
                   input=sql, text=True, check=True)
    # Cache reload can be asynchronous. Require actual PostgREST response.
    for _ in range(20):
        status, _ = anon.rest("GET", "published_properties", {"select": "id", "limit": "1"})
        if status == 200:
            break
        time.sleep(1)
    require(status == 200, f"PostgREST schema unavailable ({status})")

    sessions = {}
    for role, (email, password, _) in accounts.items():
        status, session = anon.call("POST", "/auth/v1/token?grant_type=password", {"email": email, "password": password})
        require(status == 200 and session and session.get("access_token"), f"Local Auth login failed: {role} ({status})")
        sessions[role] = API(url, anon_key, session["access_token"])
    print("PASS: real local Auth fixture creation and three logins", flush=True)

    def check_roles(anonymous, manager, pid, fields):
        for role in ("ordinary", "inactive"):
            api = sessions[role]
            status, result = api.rest("GET", "properties", {"select": "id,owner_contact_phone", "id": "eq." + pid})
            require(status in (401, 403) or (status == 200 and result == []), f"{role} read pending private data")
            status, _ = api.rest("PATCH", "properties", {"id": "eq." + pid}, {"status": "approved"}, prefer="return=minimal")
            require(status in (200, 204, 400, 401, 403), f"Unexpected {role} approval response ({status})")
            status, _ = api.rest("POST", "properties", body={**fields, "id": str(uuid.uuid4()), "status": "approved"}, prefer="return=minimal")
            require(status in (400, 401, 403), f"{role} could insert an approved listing")
            uid = accounts[role][2]
            status, _ = api.rest("PATCH", "admin_users", {"user_id": "eq." + uid}, {"active": True}, prefer="return=minimal")
            require(status in (200, 204, 400, 401, 403), f"Unexpected {role} membership update ({status})")
            status, _ = api.rest("POST", "admin_users", body={"user_id": uid, "active": True}, prefer="return=minimal")
            require(status in (400, 401, 403, 409), f"{role} could insert privileged membership")
            status, rows = manager.rest("GET", "admin_users", {"select": "active", "user_id": "eq." + uid})
            require(status == 200 and (rows == [] if role == "ordinary" else rows == [{"active": False}]), f"{role} escalated membership")
            status, rows = manager.rest("GET", "properties", {"select": "status,owner_contact_phone", "id": "eq." + pid})
            require(status == 200 and rows and rows[0]["status"] == "pending" and rows[0]["owner_contact_phone"] == fields["owner_contact_phone"],
                    f"{role} bypassed pending approval or manager cannot review private details")
        print("PASS: ordinary and inactive accounts cannot view pending private data, publish or self-promote", flush=True)

    exercise(url, anon_key, accounts["active"][0], accounts["active"][1], anon_token=anon_key, check_roles=check_roles,
             check_freeze=lambda a,m,p,k: exercise_freeze(a,m,p,k,sessions))

    item = {"account_id": "100", "phone_number_id": "200", "message_id": "wamid.fixture." + uuid.uuid4().hex,
            "sender_id": "0000000000", "kind": "text", "timestamp": 1798470000,
            "text": "Synthetic listing for test only", "media_id": ""}
    def rpc(api, items):
        return api.call("POST", "/rest/v1/rpc/store_whatsapp_intake", {"p_messages": items})
    for api in (anon, sessions["ordinary"], sessions["inactive"], sessions["active"]):
        status, _ = rpc(api, [item])
        require(status in (401, 403, 404), f"Unprivileged RPC unexpectedly allowed ({status})")
    # Separate clients make overlapping delivery requests through real PostgREST.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i in range(5):
            sample = item if i == 0 else {**item, "message_id": "wamid.race." + uuid.uuid4().hex}
            results = list(pool.map(lambda _: rpc(API(url, service_key, service_key), [sample]), range(4)))
            require(all(status == 200 and result == 1 for status, result in results),
                    f"Concurrent intake statuses {[status for status, _ in results]}")
    manager = sessions["active"]
    status, records = manager.rest("GET", "whatsapp_messages", {"select": "id,message_text,processing_status", "wa_message_id": "eq." + item["message_id"]})
    require(status == 200 and len(records) == 1 and records[0]["processing_status"] == "received"
            and records[0]["message_text"] == item["text"], "Concurrent replay created duplicates or altered the source")
    for api in (anon, sessions["ordinary"], sessions["inactive"]):
        status, rows = api.rest("GET", "whatsapp_messages", {"select": "id,message_text", "wa_message_id": "eq." + item["message_id"]})
        require(status in (401, 403) or (status == 200 and rows == []), "Private inbox leaked")
    new = {**item, "message_id": "wamid.fixture." + uuid.uuid4().hex}
    status, _ = rpc(server, [new, {**item, "text": "Different contents"}])
    require(status == 409, f"Conflicting replay was not rejected ({status})")
    status, rows = manager.rest("GET", "whatsapp_messages", {"select": "id", "wa_message_id": "eq." + new["message_id"]})
    require(status == 200 and rows == [], "Failed batch did not roll back")
    print("PASS: real PostgREST WhatsApp RPC authorization, concurrent replay, privacy and atomic rollback", flush=True)

    fixture = dict(item, account_id=SCOPE[0], phone_number_id=SCOPE[1])
    ids, media = exercise_webhook(anon, server, sessions, fixture)
    exercise_media(anon, server, sessions, fixture, container, ids, media)
    exercise_notices(anon, server, sessions, accounts, container)
    # Last only: the disposable proof moves the old service RPC out of public.
    require(rpc(server, [dict(item, message_id="fixture")]) == (200, 1), "Writer guard fixture")
    writer_review(container, anon, sessions, item, server)
    print("PASS: isolated Supabase Auth + REST + Storage integration", flush=True)


def writer_review(container, anon, sessions, item, server):
    writer = (Path(__file__).resolve().parents[1] / "supabase/staging/writer.sql.in").read_text()
    source = dict(item, account_id="123456", phone_number_id="987654", message_id="wamid.writer.review")
    batch = json.dumps([source])
    assert "'" not in batch
    sql = ("begin; set local aqaba.writer_proof='disposable';\n" +
           writer.replace("@TARGET@", "inet_client_addr() is null") + """
        do $$begin
          if has_column_privilege('ci_wa_writer','public.properties','owner_contact_phone','select')
             or has_column_privilege('ci_wa_writer','public.whatsapp_messages','sender_phone','select')
          then raise exception 'Owner data accessible'; end if;
        end$$;
        set local role ci_wa_writer;
        """ + f"select ci_intake.store_whatsapp_intake('{batch}'::jsonb);\n" * 2 + "commit;")
    result = subprocess.run(["docker","exec","-i",container,"psql","-XqAt","-U","postgres",
                             "-d","postgres","-v","ON_ERROR_STOP=1"], input=sql, text=True,
                            stdout=subprocess.PIPE, check=True)
    require(result.stdout.splitlines()==["1","1"], "Writer acknowledgements")
    manager = sessions["active"]
    query = dict(select="id,message_text,sender_phone", wa_message_id="eq."+source["message_id"])
    status, rows = manager.rest("GET","whatsapp_messages",query)
    require(status==200 and len(rows)==1 and rows[0]["message_text"]==source["text"], "Writer inbox")
    for client in (anon,sessions["ordinary"],sessions["inactive"]):
        status, data = client.rest("GET","whatsapp_messages",query)
        require(status in (401,403) or (status==200 and data==[]), "Writer source exposed")
    # The existing open-budget buyer test expects an otherwise empty catalog.
    status, previous = manager.rest("GET", "properties", {"select":"id", "status":"eq.approved"})
    require(status == 200, "Cannot enumerate earlier CI fixtures")
    for listing in previous:
        status, _ = manager.rest("PATCH", "properties", {"id":"eq."+listing["id"]},
                                 {"status":"rejected"}, prefer="return=minimal")
        require(status in (200,204), "Earlier fixture withdrawal failed")
    require(anon.rest("GET", "published_properties", {"select":"id"}) == (200, []), "Catalog not isolated")
    exercise_review(anon, server, sessions, rows[0]["id"])
    print("PASS: restricted writer replay through Auth review, approval, manual/blocked channels and withdrawal")


if __name__ == "__main__":
    run()
