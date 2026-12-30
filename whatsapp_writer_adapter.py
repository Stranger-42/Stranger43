"""Unregistered text adapter. Only inject a trusted, fresh writer connection.

No driver, DSN, credentials or endpoint accepted from webhook data. Before
any external integration isolate libpq from inherited PG*, service/pass files
and DSNs, pin the reviewed host, role, CA and verify-full in the factory.
"""
from contextlib import closing
import json

from whatsapp_store import create_store_batch


_CI_SQL = "SELECT ci_intake.store_whatsapp_intake(%s::jsonb)"
_STAGING_SQL = "SELECT aq_intake.store_whatsapp_intake(%s::jsonb)"


def isolated_text_store(*, connect, schema="ci_intake"):
    if schema == "ci_intake":
        statement = _CI_SQL
    elif schema == "aq_intake":
        statement = _STAGING_SQL
    else:
        raise ValueError("Unsupported writer schema")
    if not callable(connect):
        raise ValueError("Writer factory required.")

    def rpc(params):
        records = params["p_messages"]
        if any(r["kind"] != "text" or r["media_id"] != "" for r in records):
            raise ValueError("Text only.")
        data = json.dumps(records, ensure_ascii=False, allow_nan=False)
        with closing(connect()) as db:
            try:
                if db.autocommit is not False:
                    raise ValueError("Transaction required.")
                with closing(db.cursor()) as cursor:
                    cursor.execute(statement, (data,))
                    (count,), = cursor.fetchall()
                    if type(count) is not int or count != len(records):
                        raise ValueError("Unconfirmed batch.")
                db.commit()
            except Exception:
                db.rollback()
                raise
        return count

    return create_store_batch(rpc)
