"""Commit a stopped controlled effect owner's durable outcomes for receipt migration."""
import argparse
from contextlib import closing
import hashlib
from pathlib import Path
import re
import sqlite3
import sys

from load_sqlite_archive import require
from postgres_copy import HEADER, TRAILER, write_row
from sqlite_preflight import json_bytes, schema_objects, SCHEMA_DIR

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "m12/migration-fixtures"))
from local_audit_segment import owned_path, source_view, stopped_writer

CONTRACT = "writ-controlled-effect-migration-source/1"
TYPES = ("bigint", "text", "text", "text", "text", "bigint")


def capture(path, output=None):
    with stopped_writer(path) as (source, verify_source):
        for owned in (source.parent, source, Path(str(source) + ".owner")):
            owned_path(owned)
        suffix, journal_mode = source_view(source)
        with closing(sqlite3.connect(source.as_uri() + suffix, uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            with closing(sqlite3.connect(":memory:")) as expected:
                expected.executescript((SCHEMA_DIR / "effects.sql").read_text())
                require(schema_objects(db) == schema_objects(expected), "controlled owner schema differs")
            meta = dict(db.execute("SELECT key,value FROM meta"))
            require(set(meta) == {"schema_version", "ledger_id"} and meta["schema_version"] == "writ-effects-2"
                    and re.fullmatch(r"[0-9a-f]{32}", meta["ledger_id"])
                    and db.execute("PRAGMA journal_mode").fetchone() == (journal_mode,)
                    and db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",)
                    and not db.execute("PRAGMA foreign_key_check").fetchone(), "invalid controlled owner")
            ledger = meta["ledger_id"]
            commitment = hashlib.sha256(json_bytes([CONTRACT, ledger]) + b"\n")
            if output is not None:
                output.write(HEADER)
            count = 0
            for permit, tenant, key, fp, result, seq, effect_tenant, effect_key, effect_fp in db.execute("""
                SELECT c.permit_id,c.tenant_id,c.idempotency_key,c.request_fingerprint,c.result,
                       e.seq,e.tenant_id,e.idempotency_key,e.request_fingerprint
                FROM consumed_permits c LEFT JOIN effects e USING (permit_id) ORDER BY c.permit_id COLLATE BINARY"""):
                # Match the live SqliteEffectStore evidence rules for the same id.
                require(re.fullmatch(r"permit-[1-9][0-9]{0,18}", permit) and int(permit[7:]) < 2**63
                        and tenant and key and re.fullmatch(r"sha256:[0-9a-f]{64}", fp)
                        and ((result == "applied" and seq is not None and seq > 0
                              and (tenant, key, fp) == (effect_tenant, effect_key, effect_fp))
                             or (result == "failed" and seq is None)), "invalid controlled outcome")
                row = [int(permit[7:]), tenant, key, fp, result, seq]
                commitment.update(json_bytes(row) + b"\n")
                if output is not None:
                    write_row(TYPES, row, output.write)
                count += 1
            if output is not None:
                output.write(TRAILER)
            verify_source()
            return ledger, count, commitment.hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    try:
        ledger, count, pin = capture(args.source)
        print(json_bytes({"ledger_id": ledger, "records": count, "sha256": pin}).decode())
    except (OSError, ValueError, TypeError, sqlite3.Error):
        parser.exit(1, "controlled owner unavailable\n")
