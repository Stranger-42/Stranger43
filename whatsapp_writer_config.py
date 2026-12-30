"""Offline review only. No driver, credentials, DSN or runtime registration."""
import re

from deployment_config import PRODUCTION_REF

WRITER_REFS = frozenset()  # CI fixtures only
TEXT_STAGING_REFS = frozenset()


def reviewed_endpoint(*, ref, host, sslmode, schema="ci_intake"):
    if (type(ref) is not str or not re.fullmatch(r"[a-z0-9]{20}", ref)
            or ref == PRODUCTION_REF or ref in WRITER_REFS & TEXT_STAGING_REFS):
        raise ValueError("Unapproved writer project")
    if schema == "ci_intake":
        allowed = WRITER_REFS
    elif schema == "aq_intake":
        allowed = TEXT_STAGING_REFS
    else:
        raise ValueError("Unapproved writer schema")
    if (ref not in allowed or host != f"db.{ref}.supabase.co"
            or sslmode != "verify-full"):
        raise ValueError("Unapproved writer endpoint")
    return {"host": host, "port": 5432, "sslmode": sslmode, "gssencmode": "disable"}
