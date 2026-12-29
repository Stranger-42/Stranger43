"""Optional live smoke test for an isolated Supabase staging project.

Requires explicit opt-in and a disposable, active staging manager.
Never pointed at the current production project, and never uses service keys.
"""
import base64
from pathlib import Path
import json
import os
import sys
import uuid
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deployment_config import PRODUCTION_REF, approved_project, validate_public_key

PRODUCTION_EMAIL = "amerbasuoni13@gmail.com"
BUCKET = "property-images"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGPkkjdmwAaYsIoOWgkATgcAbFJ2YKEAAAAASUVORK5CYII=")


def staging_config(env):
    ref = env.get("AQABA_STAGING_REF", "").strip()
    url = env.get("AQABA_STAGING_URL", "").strip().rstrip("/")
    key = env.get("AQABA_STAGING_PUBLISHABLE_KEY", "").strip()
    email = env.get("AQABA_STAGING_MANAGER_EMAIL", "").strip()
    password = env.get("AQABA_STAGING_MANAGER_PASSWORD", "")
    approved_project("staging", ref)
    if urlsplit(url).geturl() != f"https://{ref}.supabase.co":
        raise ValueError("Staging URL must match the explicitly selected project.")
    if env.get("AQABA_E2E_CONFIRM") != f"write-test:{ref}":
        raise ValueError("Explicit staging write-test confirmation is required.")
    if not key.startswith("sb_publishable_"):
        raise ValueError("Use a staging publishable key, never a service or secret key.")
    validate_public_key(key, ref)
    if not email or email.lower() == PRODUCTION_EMAIL or not password:
        raise ValueError("Use a disposable staging manager, not the production account.")
    return url, key, email, password


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class API:
    def __init__(self, url, key, token=None):
        self.url, self.key, self.token = url, key, token
        self.opener = build_opener(NoRedirect())

    def call(self, method, path, body=None, *, binary=False, prefer=None, raw_response=False, mime="image/png"):
        headers = {"apikey": self.key}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            headers["Content-Type"] = mime if binary else "application/json"
        if prefer:
            headers["Prefer"] = prefer
        data = body if binary else json.dumps(body).encode() if body is not None else None
        try:
            with self.opener.open(Request(self.url + path, data=data, headers=headers, method=method), timeout=30) as resp:
                raw = resp.read()
                return resp.status, raw if raw_response else (json.loads(raw) if raw else None)
        except HTTPError as err:
            # Avoid printing raw bodies, which could contain sensitive data.
            return err.code, None

    def rest(self, method, table, params=None, body=None, *, prefer=None):
        path = "/rest/v1/" + table
        if params:
            path += "?" + urlencode(params)
        return self.call(method, path, body, prefer=prefer)


def approve(api, pid, revision):
    return api.rest("POST", "rpc/approve_reviewed_property",
                    body={"p_listing": pid, "p_expected": revision})


def review_fixture(manager, pid):
    code, rows = manager.rest("GET", "properties", {"id":"eq."+pid, "select":"updated_at"})
    require(code == 200 and len(rows) == 1, "Fixture revision unavailable")
    require(approve(manager, pid, rows[0]["updated_at"]) == (200, True), "Fixture approval failed")


def require(ok, label):
    if not ok:
        raise AssertionError(label)


def run(env):
    url, key, email, password = staging_config(env)
    exercise(url, key, email, password)


def exercise(url, key, email, password, *, anon_token=None, check_roles=None, check_freeze=None):
    """Shared API assertions; callers must validate their isolated environment first."""
    anon = API(url, key, anon_token)
    status, session = anon.call("POST", "/auth/v1/token?grant_type=password", {"email": email, "password": password})
    require(status == 200 and session and session.get("access_token"), "Staging manager could not sign in.")
    manager = API(url, key, session["access_token"])
    uid = session["user"]["id"]
    status, membership = manager.rest("GET", "admin_users", {"select": "active", "user_id": "eq." + uid})
    require(status == 200 and membership and membership[0]["active"], "Staging account must have an active admin membership.")

    pid, forbidden_pid = str(uuid.uuid4()), str(uuid.uuid4())
    path = f"incoming/{pid}/{uuid.uuid4().hex}.png"
    img_endpoint = f"/storage/v1/object/{BUCKET}/{path}"
    sign_endpoint = f"/storage/v1/object/sign/{BUCKET}/{path}"
    fields = {"id": pid, "title": "E2E TEST - NOT A REAL LISTING", "property_type": "land",
              "transaction_type": "sale", "region": "العقبة", "price_jod": 10000,
              "owner_contact_name": "Synthetic Test Owner", "owner_contact_phone": "0000000000",
              "owner_contact_email": "synthetic@example.invalid", "address_private": "Synthetic private address"}
    def rows(api, table, select="id,status"):
        status, result = api.rest("GET", table, {"select": select, "id": "eq." + pid})
        require(status == 200, f"Could not read {table}.")
        return result

    try:
        status, _ = anon.rest("POST", "properties", body=fields, prefer="return=minimal")
        require(status in (200, 201, 204), "Anonymous pending submission failed.")
        require(rows(manager, "properties")[0]["status"] == "pending", "Manager cannot see pending listing.")
        require(rows(anon, "published_properties") == [], "Pending listing is publicly visible.")

        status, _ = anon.rest("POST", "properties", body={**fields, "id": forbidden_pid, "status": "approved"}, prefer="return=minimal")
        require(status in (400, 401, 403), "Anonymous user could insert an approved listing.")
        status, _ = anon.rest("PATCH", "properties", {"id": "eq." + pid}, {"status": "approved"}, prefer="return=minimal")
        require(status in (200, 204, 400, 401, 403), "Unexpected anonymous update response.")
        require(rows(manager, "properties")[0]["status"] == "pending", "Anonymous user changed approval status.")

        if check_roles:
            check_roles(anon, manager, pid, fields)
        status, _ = anon.call("POST", img_endpoint, PNG, binary=True)
        require(status in (200, 201), "Pending image upload failed.")
        status, _ = anon.rest("POST", "property_images", body={"property_id": pid, "bucket_id": BUCKET,
            "object_path": path, "is_cover": True, "sort_order": 0, "alt_text": "Synthetic test"}, prefer="return=minimal")
        require(status in (200, 201, 204), "Pending image metadata insert failed.")
        status, _ = anon.call("POST", sign_endpoint, {"expiresIn": 60})
        require(status in (400, 401, 403, 404), "Pending image is accessible publicly.")

        review_fixture(manager, pid)
        public = rows(anon, "published_properties", "*")
        require(len(public) == 1 and public[0]["status"] == "approved", "Approved listing did not become public.")
        allowed = {"id", "listing_number", "title", "description", "property_type", "transaction_type", "region",
                   "neighborhood", "price_jod", "area_sqm", "bedrooms", "bathrooms", "floor", "building_floors",
                   "land_zoning", "status", "submitted_at", "approved_at", "published_at", "created_at", "updated_at", "disclosed_value_jod"}
        require(set(public[0]) <= allowed, "Unexpected fields appeared in public view.")
        status, _ = anon.rest("GET", "properties", {"select": "owner_contact_phone", "id": "eq." + pid})
        require(status in (401, 403), "Anonymous user could read private property column directly.")
        status, signed = anon.call("POST", sign_endpoint, {"expiresIn": 60})
        require(status == 200 and signed and (signed.get("signedURL") or signed.get("signedUrl")), "Approved image is not accessible.")
        signed_url = signed.get("signedURL") or signed.get("signedUrl")
        parts = urlsplit(signed_url)
        expected = f"/object/sign/{BUCKET}/{path}"
        require(not parts.scheme and not parts.netloc and not parts.fragment and parts.query
                and parts.path in (expected, "/storage/v1" + expected), "Unexpected signed image URL.")
        download_path = ("/storage/v1" if parts.path == expected else "") + parts.path + "?" + parts.query
        status, image_bytes = anon.call("GET", download_path, raw_response=True)
        require(status == 200 and image_bytes == PNG, "Signed image could not be downloaded intact.")
        if check_freeze:
            check_freeze(anon, manager, pid, path)
        print("PASS: pending -> manager approval -> public listing, private fields and image protection.")
    finally:
        # Only the exact synthetic object and the two generated IDs are removed.
        cleanup_failed = False
        try:
            if check_freeze:
                manager.rest("PATCH", "properties", {"id":"eq."+pid,"status":"eq.approved"},
                             {"status":"pending"}, prefer="return=minimal")
                manager.rest("DELETE", "property_images", {"property_id":"eq."+pid}, prefer="return=minimal")
            status, _ = manager.call("DELETE", f"/storage/v1/object/{BUCKET}", {"prefixes": [path]})
            cleanup_failed = status not in (200, 204, 404)
        except Exception:
            cleanup_failed = True
        try:
            for test_id in (pid, forbidden_pid):
                status, _ = manager.rest("DELETE", "property_images", {"property_id": "eq." + test_id}, prefer="return=minimal")
                cleanup_failed |= status not in (200, 204)
                status, _ = manager.rest("DELETE", "properties", {"id": "eq." + test_id}, prefer="return=minimal")
                cleanup_failed |= status not in (200, 204)
                status, remaining = manager.rest("GET", "properties", {"id": "eq." + test_id, "select": "id"})
                cleanup_failed |= status != 200 or remaining != []
            status, _ = manager.call("POST", sign_endpoint, {"expiresIn": 60})
            cleanup_failed |= status not in (400, 404)
        except Exception:
            cleanup_failed = True
        if cleanup_failed:
            print(f"STAGING CLEANUP REQUIRED: listing IDs {pid}, {forbidden_pid}; object {path}", file=sys.stderr)
            raise RuntimeError("Staging test cleanup could not be confirmed.")


if __name__ == "__main__":
    run(os.environ)
