"""Round-trip every converted source table through disposable PostgreSQL binary COPY."""

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "storage-fixtures"))
from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES, identifier, inspect_source


def main():
    with tempfile.TemporaryDirectory(prefix="writ-m10-copy-") as temporary:
        directory = Path(temporary)
        source = directory / "source.sqlite"
        with closing(sqlite3.connect(source)) as db:
            for sql in SCHEMA_FILES:
                db.executescript((SCHEMA_DIR / sql).read_text())
            db.execute("INSERT INTO meta VALUES ('ledger_id', ?)", ("b" * 32,))
            db.execute("INSERT INTO audit_refusals (code) VALUES ('拒否')")
            db.execute("INSERT INTO time_floor VALUES (1, -9223372036854775808, 3)")
            db.execute("""
                INSERT INTO registrations (registration_id, operation, issuer, subject, rp_id,
                    origin, ceremony_state, issued_at, expires_at, status)
                VALUES ('test', 'bootstrap', 'fixture', 'fixture', 'localhost',
                    'fixture', X'0001FF', 'now', 'later', 'issued')
            """)
            db.execute("""INSERT INTO receipts VALUES
                ('tenant', 'dispatched', ?, 'grant', 'dispatched'),
                ('tenant', 'legacy', ?, NULL, 'unknown_reconcile')""",
                       ("sha256:" + "a" * 64, "sha256:" + "b" * 64))
            db.execute("INSERT INTO grants VALUES ('grant', '{}', 123, 0, 3, 1)")
            db.execute("INSERT INTO grant_uses (label, tenant_id, idempotency_key) "
                       "VALUES ('grant','tenant','dispatched')")
            db.execute("INSERT INTO receipt_permits VALUES ('tenant','dispatched',4)")
            db.execute("UPDATE counters SET value=4 WHERE name='next_permit'")
            db.commit()

        sql = ["BEGIN;"]
        streams = {}

        def open_sink(table, names, kinds):
            ordinal = len(streams)
            streams[table] = ordinal
            name = identifier(table)
            fields = ",".join(identifier(col) for col in names)
            definitions = ",".join(f"{identifier(col)} {kind}" for col, kind in zip(names, kinds, strict=True))
            sql.extend([
                f"CREATE TEMP TABLE {name} (copy_order bigint GENERATED ALWAYS AS IDENTITY, {definitions});",
                f"\\copy {name} ({fields}) FROM '{ordinal}.input' WITH (FORMAT binary)",
                f"\\copy (SELECT {fields} FROM {name} ORDER BY copy_order) TO '{ordinal}.output' WITH (FORMAT binary)",
            ])
            return (directory / f"{ordinal}.input").open("xb")

        result = inspect_source(source, postgres=True, copy_sink=open_sink)
        sql.extend([
            """CREATE TEMP TABLE receipt_assignment (
                source_ledger text, tenant text, idempotency_key text, fingerprint text,
                project text, source_permit bigint, target_permit bigint) ON COMMIT DROP;""",
            """INSERT INTO receipt_assignment VALUES
                (repeat('b',32),'tenant','dispatched','sha256:'||repeat('a',64),'project',4,44),
                (repeat('b',32),'tenant','legacy','sha256:'||repeat('b',64),'project',NULL,NULL);""",
        ])
        projection = Path(__file__).with_name("stage_execution_receipts.sql").read_text()
        # Each negative runs on the same verified input, in a fresh transaction.
        for mutation, error in [
            ("UPDATE grants SET uses=2", "source grant consumption mismatch"),
            ("DELETE FROM grants", "source grant consumption mismatch"),
            ("DELETE FROM grant_uses", "source grant consumption mismatch"),
            ("UPDATE grant_uses SET idempotency_key='legacy'", "source grant consumption mismatch"),
            ("UPDATE grant_uses SET label='unknown'", "source grant consumption mismatch"),
            ("DELETE FROM receipt_assignment WHERE idempotency_key='legacy'", "assignment mismatch"),
            ("UPDATE receipt_assignment SET idempotency_key='extra' WHERE idempotency_key='legacy'", "assignment mismatch"),
            ("UPDATE receipt_assignment SET fingerprint='other'", "assignment mismatch"),
            ("UPDATE receipt_assignment SET project=''", "assignment mismatch"),
            ("UPDATE receipt_assignment SET source_ledger=repeat('f',32)", "assignment mismatch"),
            ("UPDATE receipt_assignment SET source_permit=5 WHERE source_permit=4", "assignment mismatch"),
            ("UPDATE receipt_assignment SET target_permit=1 WHERE target_permit IS NULL", "assignment mismatch"),
            ("INSERT INTO receipt_assignment SELECT source_ledger, tenant, idempotency_key, fingerprint, "
             "'different-project', source_permit, target_permit FROM receipt_assignment", "duplicate key"),
            ("INSERT INTO receipt_permits (tenant_id, idempotency_key, permit_number) "
             "VALUES ('tenant','orphan',5)", "orphan source receipt permit"),
        ]:
            failed = subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], cwd=directory,
                                    input="\n".join([*sql, mutation + ";", projection]), capture_output=True, text=True)
            if failed.returncode == 0 or error not in failed.stderr:
                raise AssertionError(f"invalid staged receipt projection did not fail with {error}")
        sql.append(projection)
        sql.append("SELECT source_seq, label, project, idempotency_key FROM staged_grant_use;")
        sql.append("""SELECT project, idempotency_key, permit, grant_label, outstanding_charge
                      FROM staged_execution_receipt ORDER BY idempotency_key;""")
        sql.extend([
            "SELECT code FROM audit_refusals;",
            "SELECT floor_s FROM time_floor;",
            "SELECT encode(ceremony_state, 'hex'), public_material IS NULL FROM registrations;",
            "ROLLBACK;",
        ])
        run = subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], cwd=directory,
                             input="\n".join(sql) + "\n", capture_output=True, text=True, check=True)
        if run.stdout.splitlines() != ["1|grant|project|dispatched", "project|dispatched|44|grant|t", "project|legacy|||t",
                                      "拒否", "-9223372036854775808", "0001ff|t"]:
            raise AssertionError("PostgreSQL did not retain the source field values")
        for table, ordinal in streams.items():
            expected = result["postgres_copy"]["tables"][table]
            with (directory / f"{ordinal}.output").open("rb") as exported:
                if hashlib.file_digest(exported, "sha256").hexdigest() != expected["sha256"]:
                    raise AssertionError(f"PostgreSQL readback differs for {table}")
        print(f"PostgreSQL binary COPY round trip verified {len(streams)} source tables")


if __name__ == "__main__":
    main()
