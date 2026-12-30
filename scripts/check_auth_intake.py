"""Disposable GitHub runner only. No remote URL, hosted renderer or service key."""
import base64
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_writer_wsgi import post, HOST
from test_whatsapp_inbox import CONFIG, message, payload
from whatsapp_webhook_wsgi import create_application, https_only
from whatsapp_auth_http import AuthRPC
from whatsapp_store import create_store_batch


def check():
    project = os.environ["AQABA_LOCAL_E2E"]
    if (not __debug__ or os.environ.get("GITHUB_ACTIONS") != "true"
            or not re.fullmatch(r"aqaba-ci-[0-9]+-[0-9]+", project)
            or project != f"aqaba-ci-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"):
        raise SystemExit("Isolated runner required")
    container = "supabase_db_" + project
    status_file = Path(sys.argv[1]).resolve()
    assert status_file.parent.parent == Path(os.environ["RUNNER_TEMP"]).resolve()
    assert status_file.parent.name.startswith("aqaba-supabase.")
    status = json.loads(status_file.read_text())
    assert status["API_URL"] == "http://127.0.0.1:54321"
    key = status["ANON_KEY"]
    issuer = status["API_URL"] + "/auth/v1"
    assert subprocess.check_output(["docker", "inspect", "--format", "{{.Name}}",
                                    container], text=True).strip() == "/" + container

    def sql(query, reject=False):
        result = subprocess.run(["docker", "exec", "-i", container, "psql", "-XqAt",
                                 "-h", "/var/run/postgresql", "-U", "postgres", "-d", "postgres",
                                 "-v", "ON_ERROR_STOP=1"], input=query, text=True,
                                capture_output=True, timeout=30)
        if reject:
            assert result.returncode and "API drift" in result.stderr, ("unexpected grant outcome", query[:58], result.returncode)
        elif result.returncode:
            raise RuntimeError("Fixture SQL failed: " + result.stderr.splitlines()[0][:130])
        return result.stdout.strip()

    def request(path, token, data=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", 54321, timeout=6)
        try:
            h = {"apikey": key, "Authorization": "Bearer " + token,
                 "Content-Type": "application/json", **(headers or {})}
            c.request("GET" if data is None else "POST", path,
                      None if data is None else json.dumps(data), h)
            response = c.getresponse()
            return response.status, response.read(65536)
        finally:
            c.close()

    def claims(token):
        raw = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))

    assert claims(key)["role"] == "anon"
    folder = ROOT / "supabase/staging"
    target = "inet_client_addr() is null"
    base = (folder / "text_review.sql.in").read_text()
    sql(base.replace("@TARGET@", target).replace("@ACCOUNT@", "123456").replace("@PHONE@", "987654"))
    print("PASS pristine local base")

    lab = folder / "ci_manager"
    sql((lab / "hook.sql").read_text().replace("@TARGET@", target))

    def signup():
        credentials = {"email": uuid.uuid4().hex + "@example.com", "password": secrets.token_urlsafe(32)}
        assert request("/auth/v1/signup", key, credentials | {"data": {"role": "lab_manager"}})[0] in (200, 201)
        code, raw = request("/auth/v1/token?grant_type=password", key, credentials)
        assert code == 200
        token = json.loads(raw)["access_token"]
        code, raw = request("/auth/v1/user", token)
        assert code == 200
        uid = str(uuid.UUID(json.loads(raw)["id"]))
        c = claims(token)
        for name, expected in dict(sub=uid, iss=issuer, aud="authenticated",
                                   role="authenticated", is_anonymous=False).items():
            assert c.get(name) == expected, "Unexpected GoTrue claim: " + name
        return uid, token, credentials

    uid, service, login = signup()
    other_uid, other, other_login = signup()
    assert uid != other_uid and sql("select count(*) from auth.users") == "2"
    print("PASS GoTrue signup, password sign-in and verified user, issuer, audience, role, sub")
    guard = (folder / "auth_admission.sql").read_text()
    wrapper = (folder / "auth_wrapper.sql.in").read_text()
    sql(wrapper.replace("@TARGET@", target).replace("@UID@", uid)
        .replace("@ISSUER@", issuer).replace("@CHECK@", guard))
    print("effective auth schema/uid, wrapper schema/rpc, core schema/rpc, binding uid",
          sql("""select has_schema_privilege('aq_text_writer','auth','usage'),
            has_function_privilege('aq_text_writer','auth.uid()','execute'),
            has_schema_privilege('authenticated','aq_api','usage'),
            has_function_privilege('authenticated','aq_api.accept_text(jsonb)','execute'),
            has_schema_privilege('aq_text_writer','aq_intake','usage'),
            has_function_privilege('aq_text_writer','aq_intake.store_whatsapp_intake(jsonb)','execute'),
            has_column_privilege('aq_text_writer','aq_gate.allowed','uid','select')"""))
    for subject, expected in ((other_uid, "0"), (uid, "1")):
        assert sql(f"""begin;
            grant aq_text_writer to postgres;
            set local role aq_text_writer;
            set local request.jwt.claims = '{{"sub":"{subject}"}}';
            select count(uid) from aq_gate.allowed;
            rollback;""") == expected
    print("PASS auth.uid RLS binding visibility other=0 service=1")
    for drift in ("create table public.buyer(id int); grant insert on public.buyer to authenticated;",
                  "create function public.review() returns integer language sql as $$select 1$$;"
                  "grant execute on function public.review() to authenticated;"):
        sql("begin;" + drift + guard + "rollback;", reject=True)
    # Only this disposable stack. Configure after schema creation so the API
    # health endpoint never has a missing default schema during CLI startup.
    sql("alter role authenticator set pgrst.db_schemas = 'aq_api'; "
        "notify pgrst, 'reload config'; notify pgrst, 'reload schema';")
    print("PASS NOLOGIN and ACL, future buyer and review grants rejected")

    def api(body, jwt=service, extra=None):
        return request("/rest/v1/rpc/accept_text", jwt, body, extra)

    def count():
        return int(sql("select count(*) from private.whatsapp_messages"))

    record = dict(account_id="123456", phone_number_id="987654", sender_id="999",
                  message_id="mock.1", timestamp=1798466400, kind="text", text="sample", media_id="")
    body = {"p_messages": [record]}
    for _ in range(30):
        if api(body, other, {"Content-Profile": "aq_api"})[0] == 403:
            break
        time.sleep(.25)
    else:
        code, raw = api(body, other, {"Content-Profile": "aq_api"})
        kind = json.loads(raw).get("code", "")
        raise AssertionError(f"RPC rejection mismatch {code} {kind if re.fullmatch('[A-Z0-9]+', str(kind)) else 'other'}")
    assert count() == 0
    for schema in ("public", "graphql", "graphql_public", "auth", "storage", "realtime",
                   "private", "aq_gate", "aq_intake"):
        code, raw = request("/rest/v1/", service, headers={"Accept-Profile": schema})
        assert code == 406 and json.loads(raw)["code"] == "PGRST106", schema
    for path in ("rpc/store_whatsapp_intake", "whatsapp_messages", "rpc/create_whatsapp_draft",
                 "buyer_requests", "allowed"):
        assert request("/rest/v1/" + path, service, body)[0] == 404
    assert request("/auth/v1/admin/users", service)[0] in (401, 403)
    code, raw = request("/storage/v1/bucket", service)
    assert code == 200 and json.loads(raw) == []
    print("PASS only aq_api exposed, Auth admin denied, Storage empty, Realtime publication checked")
    prefix, sig = service.rsplit(".", 1)
    forged = prefix + "." + ("A" if sig[0] != "A" else "B") + sig[1:]
    assert api(body, forged)[0] == 401
    assert api(body, key)[0] in (401, 403, 404)
    assert api(body, other, {"X-User-Id": uid, "X-Request-Jwt-Claim-Sub": uid})[0] == 403
    assert api(body | {"sub": uid}, other)[0] in (400, 403, 404)
    for change in (dict(account_id="3"), dict(phone_number_id="4"), dict(kind="image", media_id="1")):
        code, raw = api({"p_messages": [record, record | change]})
        error = json.loads(raw)
        if code != 400 or not isinstance(error, dict) or error.get("code") != "22023":
            detail = error if isinstance(error, dict) else {}
            label = detail.get("message")
            state = detail.get("code", "")
            print("Unexpected rejection", code, state if re.fullmatch("[A-Z0-9]+", str(state)) else "-",
                  label if re.fullmatch(
                      r"permission denied for (schema|function|table|relation|policy) [a-z_]+", str(label))
                  else "other")
            raise AssertionError("Expected invalid intake values")
    assert count() == 0
    print("PASS anonymous, other, signature, UID spoofing, media and source rejection")

    def adapter(subject, credentials):
        return AuthRPC(status["API_URL"], subject, key, **credentials)

    for bad in (adapter(uid, other_login), adapter(other_uid, other_login),
                adapter(uid, login | {"password": secrets.token_urlsafe(32)})):
        rejected = https_only(create_application(CONFIG, create_store_batch(bad), text_only=True), HOST)
        assert post(rejected, payload(message())) == (503, b"Retry later")
        assert count() == 0 and bad._session is None
    rpc = adapter(uid, login)
    app = https_only(create_application(CONFIG, create_store_batch(rpc), text_only=True), HOST)
    seen = []

    def observe(status):
        seen.append((status, count()))

    assert post(app, payload(message()), on_status=observe)[0] == 200
    access, refresh, _ = rpc._session
    rpc._session = access, refresh, 0
    assert post(app, payload(message()), on_status=observe)[0] == 200
    assert rpc._session[1] != refresh
    print("PASS Auth HTTP verified identity, refusal, refresh rotation and duplicate")
    conflict = payload(message(number=2), message(text={"body": "changed"}))
    assert post(app, conflict, on_status=observe) == (503, b"Retry later")
    assert seen == [(200, 1), (200, 1), (503, 1)]
    # Isolated second phase. No message text, property fields, valuation or publication.
    manager_id, before, credentials = signup()
    assert claims(before)["role"] == "authenticated"
    sql((lab / "manager.sql").read_text().replace("@TARGET@", target)
        .replace("@MANAGER@", manager_id).replace("@ISSUER@", issuer))
    admission = guard + (lab / "admit.sql").read_text()
    sql(admission)
    for drift in ("grant select on private.whatsapp_messages to lab_manager;",
                  "grant update on lab_bind.manager to lab_bridge;",
                  "grant lab_bridge to postgres; set local role lab_bridge; "
                  "grant execute on function lab_review.review_text(uuid,boolean) to authenticated; "
                  "reset role; revoke lab_bridge from postgres;"):
        sql("begin;" + drift + admission + "rollback;", reject=True)
    sql("alter role authenticator set pgrst.db_schemas = 'aq_api,lab_review'; "
        "notify pgrst, 'reload config'; notify pgrst, 'reload schema';")

    def sign_in(expected):
        status_code, result = request("/auth/v1/token?grant_type=password", key, credentials)
        assert status_code == 200
        jwt = json.loads(result)["access_token"]
        assert claims(jwt)["role"] == expected and claims(jwt)["sub"] == manager_id
        return jwt

    manager = sign_in("lab_manager")

    def review(jwt, params=None):
        return request("/rest/v1/rpc/review_text", jwt, params or {},
                       {"Content-Profile": "lab_review", "X-User-Id": manager_id,
                        "X-Role": "lab_manager"})

    for _ in range(30):
        code, raw = review(manager)
        if code == 200:
            break
        time.sleep(.25)
    assert code == 200, code
    row, = json.loads(raw)
    assert set(row) == {"source_id", "state", "draft_id"} and row["state"] == "received"
    params = {"p_source": row["source_id"], "p_consent": True}
    assert api(body, manager)[0] in (401, 403, 404)
    assert review(manager, {"p_source": row["source_id"]})[0] == 403
    for denied in (service, before, other, key, forged):
        assert review(denied, params)[0] in (401, 403, 404)
    print("PASS GoTrue bound manager, metadata spoof denied, reciprocal isolation and ACL drift")

    sql("""create function lab_bind.abort_commit() returns trigger language plpgsql as $abort$
        begin raise exception 'fixture rollback'; end$abort$;
        revoke all on function lab_bind.abort_commit() from public,anon,authenticated,service_role;
        create constraint trigger abort_commit after insert on private.lab_pending
        deferrable initially deferred for each row execute function lab_bind.abort_commit();""")
    assert review(manager, params)[0] >= 400
    assert sql("select count(*) from private.lab_pending") == "0"
    sql("drop trigger abort_commit on private.lab_pending")
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: review(manager, params), range(8)))
    assert len(set(results)) == 1 and results[0][0] == 200
    draft, = json.loads(results[0][1])
    assert draft["state"] == "pending" and draft["draft_id"]
    assert sql("select count(*) from private.lab_pending where status='pending'") == "1"
    sql("delete from lab_bind.manager")
    assert review(manager, params)[0] == 403 and review(manager)[0] == 403
    assert review(sign_in("authenticated"))[0] in (403, 404)
    sql(admission)
    print("PASS commit rollback, eight calls one private pending link, stale and fresh access denied")
    sql("delete from aq_gate.allowed")
    assert api(body)[0] == 403 and count() == 1
    sql(guard)
    print("PASS independent committed rows at ACK 200:1 200:1 503:1 and signed JWT denied after revocation")


if __name__ == "__main__":
    check()
