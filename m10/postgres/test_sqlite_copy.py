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
            "SELECT code FROM audit_refusals;",
            "SELECT floor_s FROM time_floor;",
            "SELECT encode(ceremony_state, 'hex'), public_material IS NULL FROM registrations;",
            "ROLLBACK;",
        ])
        run = subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], cwd=directory,
                             input="\n".join(sql) + "\n", capture_output=True, text=True, check=True)
        if run.stdout.splitlines() != ["拒否", "-9223372036854775808", "0001ff|t"]:
            raise AssertionError("PostgreSQL did not retain the source field values")
        for table, ordinal in streams.items():
            expected = result["postgres_copy"]["tables"][table]
            with (directory / f"{ordinal}.output").open("rb") as exported:
                if hashlib.file_digest(exported, "sha256").hexdigest() != expected["sha256"]:
                    raise AssertionError(f"PostgreSQL readback differs for {table}")
        print(f"PostgreSQL binary COPY round trip verified {len(streams)} source tables")


if __name__ == "__main__":
    main()
