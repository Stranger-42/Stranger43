"""Fail-closed deployment settings; no network or Streamlit dependency."""
import base64
import json
import re
from dataclasses import dataclass, field

PRODUCTION_REF = "dbqjjxvftbvekjakzdkf"

# Keep empty until a dedicated, data-free Aqaba staging project is provisioned
# and independently verified. Add ONLY its exact ref in a reviewed code change.
# This prevents accidental use of any other Supabase project.
APPROVED_STAGING_REFS = frozenset()


@dataclass(frozen=True)
class Deployment:
    mode: str
    ref: str
    url: str
    key: str = field(repr=False)


def _setting(get, name):
    value = get(name)
    return value.strip() if isinstance(value, str) else ""


def approved_project(mode, ref):
    if not re.fullmatch(r"[a-z0-9]{20}", ref):
        raise ValueError("Invalid project reference.")
    if mode == "production":
        if ref != PRODUCTION_REF:
            raise ValueError("Production project is not approved.")
    elif mode == "staging":
        if ref == PRODUCTION_REF or ref not in APPROVED_STAGING_REFS:
            raise ValueError("Staging project is not approved.")
    else:
        raise ValueError("Explicit environment is required.")
    return ref


def validate_public_key(key, ref):
    if re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", key):
        # Modern publishable keys are opaque. The selected project's server
        # validates their binding; it cannot be verified offline.
        return
    # Legacy anon JWT only. Inspect claims as a local safety check, not
    # authentication: Supabase must verify the actual token signature.
    try:
        parts = key.split(".")
        if len(parts) != 3 or not all(parts):
            raise ValueError()
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        if payload.get("role") != "anon" or payload.get("ref") != ref:
            raise ValueError()
    except (ValueError, TypeError, AttributeError, UnicodeError):
        raise ValueError("A matching publishable or legacy anon key is required.") from None


def validate_deployment(get):
    mode = _setting(get, "AQABA_ENVIRONMENT")
    ref = approved_project(mode, _setting(get, "AQABA_PROJECT_REF"))
    url = _setting(get, "SUPABASE_URL")
    expected_url = f"https://{ref}.supabase.co"
    if url not in (expected_url, expected_url + "/"):
        raise ValueError("An explicit URL matching the approved project is required.")
    if mode == "production" and _setting(get, "AQABA_PRODUCTION_CONFIRM") != f"production:{ref}":
        raise ValueError("Explicit production confirmation is required.")
    key = _setting(get, "SUPABASE_PUBLISHABLE_KEY") or _setting(get, "SUPABASE_ANON_KEY")
    validate_public_key(key, ref)
    return Deployment(mode, ref, expected_url, key)
