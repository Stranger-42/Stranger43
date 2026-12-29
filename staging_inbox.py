"""Empty staging project only. Never accepts a DSN, SQL path or project URL."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess

from deployment_config import approved_project

ROOT = Path(__file__).resolve().parent / "supabase"


def package():
    template = (ROOT / "staging/inbox.sql.in").read_text()
    rpc = (ROOT / "changes/whatsapp_intake_review.sql").read_text()
    header, marker, body = rpc.partition("\nbegin;\n")
    if (not marker or not body.endswith("\ncommit;\n")
            or any(not line.startswith("--") for line in header.splitlines())
            or template.count("@INTAKE@") != 1 or template.count("@TARGET@") != 1):
        raise ValueError("Review SQL boundaries")
    return template.replace("@INTAKE@", body.removesuffix("\ncommit;\n"))


def digest():
    return hashlib.sha256(package().encode()).hexdigest()


def install(ref, ack):
    approved_project("staging", ref)
    sql = package()
    fingerprint = hashlib.sha256(sql.encode()).hexdigest()
    if ack != f"EMPTY-STAGING/{ref}/{fingerprint}":
        raise ValueError("Target and package confirmation required")
    # Direct TLS only. No inherited PGHOSTADDR, service file or connection options.
    env = {"PGSSLMODE": "verify-full", "PGSSLROOTCERT": os.environ["STAGING_CA"],
           "PGPASSFILE": os.environ["STAGING_PASSFILE"], "PGCONNECT_TIMEOUT": "10",
           "PGGSSENCMODE": "disable"}
    result = subprocess.run(
        ["/usr/bin/psql", "-X", "-w", "-v", "ON_ERROR_STOP=1", "-U", "postgres",
         "-d", "postgres", "-h", f"db.{ref}.supabase.co", "-p", "5432"],
        env=env, input=sql.replace("@TARGET@", "inet_client_addr() is not null"),
        text=True, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError("Installation unconfirmed. Inspect schema before retry.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--install", nargs=2, metavar=("REF", "ACK"))
    args = parser.parse_args()
    if args.install:
        install(*args.install)
    else:
        print(digest())
