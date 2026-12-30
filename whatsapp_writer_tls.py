"""Unregistered Linux text-writer factory. No site credentials or DSN."""
import hashlib
import os
from pathlib import Path
import tempfile
import threading
from types import MappingProxyType

from whatsapp_writer_config import reviewed_endpoint

# Only a separate review may pin an official root certificate for a ref.
_ROOTS = MappingProxyType({})
_LIMIT = threading.BoundedSemaphore(2)  # per process
_ROLE = "aq_text_writer"


class WriterUnavailable(RuntimeError):
    def __init__(self):
        super().__init__("Text writer unavailable")


class _Lease:
    """Only the interface used by the closing() adapter."""

    def __init__(self, db):
        self._db = db

    @property
    def autocommit(self):
        return self._db.autocommit

    def cursor(self):
        return self._db.cursor()

    def commit(self):
        self._db.commit()

    def rollback(self):
        self._db.rollback()

    def close(self):
        db, self._db = self._db, None
        if db is not None:
            try:
                db.close()
            finally:
                _LIMIT.release()


def _open(endpoint, password, ca):
    import psycopg

    if psycopg.__version__ != "3.2.13" or psycopg.pq.version() < 160000:
        raise WriterUnavailable()
    db = None
    try:
        # No default client certificates, CRLs or password files from HOME.
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            cert = root / "ca.pem"
            cert.write_bytes(ca)
            db = psycopg.connect(
                **endpoint, user=_ROLE, dbname="postgres", password=password,
                sslrootcert=str(cert), sslcert=str(root / "unused.crt"),
                sslkey=str(root / "unused.key"), sslcrl=str(root / "unused.crl"),
                passfile="/dev/null", channel_binding="require",
                require_auth="scram-sha-256", connect_timeout=5,
                options="-c search_path=pg_catalog -c statement_timeout=5000 "
                        "-c lock_timeout=2000 -c idle_in_transaction_session_timeout=10000",
                autocommit=False, prepare_threshold=None,
            )
        if not db.pgconn.ssl_in_use or db.autocommit:
            raise WriterUnavailable()
        with db.cursor() as cursor:
            cursor.execute("SELECT session_user, current_user, current_database()")
            if cursor.fetchone() != (_ROLE, _ROLE, "postgres"):
                raise WriterUnavailable()
        return _Lease(db)
    except BaseException:
        if db is not None:
            db.close()
        raise


def staging_factory(*, ref, ca, password):
    """Trusted startup only. Nothing registers this callable."""
    endpoint = reviewed_endpoint(ref=ref, host=f"db.{ref}.supabase.co",
                                 sslmode="verify-full", schema="aq_intake")
    if (type(ca) is not bytes or not 0 < len(ca) <= 65536
            or hashlib.sha256(ca).hexdigest() != _ROOTS.get(ref)
            or type(password) is not str or not 32 <= len(password) <= 256
            or not password.isascii() or not password.isalnum()
            or password.startswith("eyJ")):
        raise WriterUnavailable()

    def connect():
        if any(k.upper().startswith(("PG", "OPENSSL_", "DATABASE_URL", "DATABASE_DSN",
                                     "SSL_CERT_", "SSLKEYLOGFILE")) for k in os.environ):
            raise WriterUnavailable()
        if not _LIMIT.acquire(blocking=False):
            raise WriterUnavailable()
        try:
            return _open(endpoint, password, ca)
        except BaseException as exc:
            _LIMIT.release()
            if not isinstance(exc, Exception):
                raise
        # Outside the exception handler: no driver traceback or connection details.
        raise WriterUnavailable()

    return connect
