"""Read-only source census for a production Writ SQLite ledger migration."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "persistence" / "sqlite" / "src"
SCHEMA_FILES = ("schema.sql", "schema_v4.sql", "schema_v5.sql", "schema_v6.sql")
REVISION = "writ-ledger-6"
CONTRACT = "writ-sqlite-migration-preflight/1"
MAX_POSTGRES_BIGINT = (1 << 63) - 1


class PreflightError(ValueError):
    """An expected, sanitized source admission failure."""


def json_bytes(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")


def schema_objects(connection):
    return connection.execute(
        "SELECT type, name, tbl_name, coalesce(sql, '') FROM sqlite_master "
        "WHERE substr(name, 1, 7) <> 'sqlite_' ORDER BY type, name, tbl_name, sql"
    ).fetchall()


def expected_schema():
    with closing(sqlite3.connect(":memory:")) as connection:
        for name in SCHEMA_FILES:
            connection.executescript((SCHEMA_DIR / name).read_text(encoding="utf-8"))
        return schema_objects(connection)


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


def scalar(connection, query, params=()):
    result = connection.execute(query, params).fetchone()
    return None if result is None else result[0]


def digest_rows(connection, tables, schema_digest):
    digest = hashlib.sha256()
    digest.update(json_bytes([CONTRACT, schema_digest]) + b"\n")
    table_counts = {}
    for table in tables:
        quoted_table = identifier(table)
        columns = connection.execute(f"PRAGMA table_info({quoted_table})").fetchall()
        # Production tables have declared keys. sqlite_sequence's name column
        # identifies its counters; ordering on every column also handles repeats.
        key_columns = sorted((column[5], column[1]) for column in columns if column[5])
        order_columns = [name for _, name in key_columns] or [column[1] for column in columns]
        ordering = ", ".join(identifier(name) + " COLLATE BINARY" for name in order_columns)
        digest.update(json_bytes([table, [column[1] for column in columns]]) + b"\n")
        count = 0
        for row in connection.execute(f"SELECT * FROM {quoted_table} ORDER BY {ordering}"):
            encoded = [{"bytes_hex": field.hex()} if type(field) is bytes else field for field in row]
            digest.update(json_bytes(encoded) + b"\n")
            count += 1
        table_counts[table] = count
    return digest.hexdigest(), table_counts


def inspect_source(path):
    """Inspect one snapshot, returning a row commitment and aggregate source facts."""
    expected = expected_schema()
    schema_digest = hashlib.sha256(json_bytes(expected)).hexdigest()
    tables = sorted([name for kind, name, _, _ in expected if kind == "table"] + ["sqlite_sequence"])
    uri = Path(path).absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA trusted_schema = OFF")
        connection.execute("BEGIN")
        if schema_objects(connection) != expected:
            raise PreflightError("source schema differs from the supported production ledger")
        meta = dict(connection.execute("SELECT key, value FROM meta"))
        if meta.get("schema_version") != REVISION:
            raise PreflightError("unsupported source ledger revision")
        if not re.fullmatch(r"[0-9a-f]{32}", meta.get("ledger_id", "")):
            raise PreflightError("invalid source ledger identity")
        epoch_text = meta.get("owner_epoch", "")
        if not re.fullmatch(r"[0-9]{1,20}", epoch_text) or int(epoch_text) >= 1 << 64:
            raise PreflightError("invalid source epoch")
        if scalar(connection, "PRAGMA integrity_check(1)") != "ok":
            raise PreflightError("source ledger failed SQLite integrity verification")
        if scalar(connection, "SELECT 1 FROM pragma_foreign_key_check LIMIT 1") is not None:
            raise PreflightError("source ledger has a foreign key violation")
        last_permit = scalar(connection, "SELECT value FROM counters WHERE name = 'next_permit'")
        maximum_permit = scalar(connection, "SELECT max(permit_number) FROM receipt_permits")
        if last_permit is None or last_permit < 0 or (maximum_permit or 0) > last_permit:
            raise PreflightError("source permit history contradicts the allocator")
        if scalar(connection, """
            SELECT 1 FROM receipts JOIN receipt_permits USING (tenant_id, idempotency_key)
            WHERE receipts.status = 'reserved' LIMIT 1
        """) is not None:
            raise PreflightError("reserved source receipt has a recorded dispatch permit")
        status_counts = dict(connection.execute("SELECT status, count(*) FROM receipts GROUP BY status"))
        unbound_permits = scalar(connection, """
            SELECT count(*) FROM receipts LEFT JOIN receipt_permits USING (tenant_id, idempotency_key)
            WHERE receipts.status <> 'reserved' AND receipt_permits.permit_number IS NULL
        """)
        content_digest, table_counts = digest_rows(connection, tables, schema_digest)
        return {
            "contract": CONTRACT,
            "source_revision": REVISION,
            "schema_sha256": schema_digest,
            "source_rows_sha256": content_digest,
            "table_counts": table_counts,
            "owner_epoch": int(epoch_text),
            "receipt_status_counts": status_counts,
            "execution_receipts_without_source_project": table_counts["receipts"],
            "nonreserved_receipts_without_permit": unbound_permits,
            "last_issued_permit": last_permit,
            "first_unallocated_permit": last_permit + 1 if last_permit < MAX_POSTGRES_BIGINT else None,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="path to the Writ SQLite ledger")
    options = parser.parse_args()
    try:
        print(json_bytes(inspect_source(options.source)).decode("ascii"))
    except PreflightError as error:
        parser.exit(1, f"SQLite migration preflight refused: {error}\n")
    except (OSError, UnicodeError, sqlite3.Error):
        parser.exit(1, "SQLite migration preflight could not read or verify the source ledger\n")


if __name__ == "__main__":
    main()
