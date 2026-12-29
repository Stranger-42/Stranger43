"""Offline review only. No driver, credentials, DSN or runtime registration."""
from deployment_config import approved_project

WRITER_REFS = frozenset()


def reviewed_endpoint(*, ref, host, sslmode):
    approved_project("staging", ref)
    if (ref not in WRITER_REFS or host != f"db.{ref}.supabase.co"
            or sslmode != "verify-full"):
        raise ValueError("Unapproved writer endpoint")
    return {"host": host, "port": 5432, "sslmode": sslmode, "gssencmode": "disable"}
