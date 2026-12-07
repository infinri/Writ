"""Conventional read-only preflight checks on the production SQLite schema."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES, inspect_source


class SqlitePreflightTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(directory) / "ledger ? test.sqlite"
        with closing(sqlite3.connect(self.database)) as source:
            source.execute("PRAGMA journal_mode = WAL")
            for name in SCHEMA_FILES:
                source.executescript((SCHEMA_DIR / name).read_text(encoding="utf-8"))
            source.execute("INSERT INTO meta VALUES ('ledger_id', ?)", ("a" * 32,))
            source.commit()

    def test_reports_exact_receipt_counters_without_mutating_source(self):
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("UPDATE counters SET value = 5 WHERE name = 'next_permit'")
            writer.executemany(
                "INSERT INTO receipts (tenant_id, idempotency_key, fingerprint, status) "
                "VALUES ('test', ?, ?, ?)",
                [("first", "sha256:" + "c" * 64, "dispatched"),
                 ("second", "sha256:" + "d" * 64, "unknown_reconcile")],
            )
            writer.execute("INSERT INTO receipt_permits VALUES ('test', 'first', 5)")
            writer.commit()
            before = self.database.read_bytes()
            captured = inspect_source(self.database)
            self.assertEqual(captured, inspect_source(self.database))
            self.assertEqual(self.database.read_bytes(), before)
            self.assertEqual(captured["execution_receipts_without_source_project"], 2)
            self.assertEqual(captured["nonreserved_receipts_without_permit"], 1)
            self.assertEqual(captured["first_unallocated_permit"], 6)
            self.assertEqual(captured["receipt_status_counts"], {"dispatched": 1, "unknown_reconcile": 1})
            writer.execute("UPDATE receipts SET status = 'observed_failure' WHERE idempotency_key = 'first'")
            writer.commit()
            changed = inspect_source(self.database)
            self.assertNotEqual(changed["source_rows_sha256"], captured["source_rows_sha256"])
            self.assertEqual(changed["schema_sha256"], captured["schema_sha256"])

    def test_refuses_schema_drift_and_broken_permit_history(self):
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("CREATE TABLE sqliteXunexpected (dirty INTEGER)")
            writer.commit()
            with self.assertRaisesRegex(ValueError, "source schema differs"):
                inspect_source(self.database)
            writer.execute("DROP TABLE sqliteXunexpected")
            writer.execute(
                "INSERT INTO receipts VALUES ('test', 'first', ?, NULL, 'dispatched')",
                ("sha256:" + "e" * 64,),
            )
            writer.execute("INSERT INTO receipt_permits VALUES ('test', 'first', 1)")
            writer.commit()
            with self.assertRaisesRegex(ValueError, "permit history contradicts"):
                inspect_source(self.database)

    def test_refuses_missing_file_without_creating_it(self):
        missing = self.database.with_name("missing.sqlite")
        with self.assertRaises(sqlite3.OperationalError):
            inspect_source(missing)
        self.assertFalse(missing.exists())
