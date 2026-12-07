"""Conventional read-only preflight checks on the production SQLite schema."""

from contextlib import closing, nullcontext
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

    def test_copy_preparation_preserves_commitment_and_refuses_unrepresentable_text(self):
        original = inspect_source(self.database)
        conversion = inspect_source(self.database, postgres=True)
        tables = conversion.pop("postgres_copy")["tables"]
        self.assertEqual(conversion, original)
        self.assertEqual(tables.keys(), original["table_counts"].keys())
        self.assertEqual(tables["sqlite_sequence"]["columns"], [("name", "text"), ("seq", "bigint")])
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("INSERT INTO audit_refusals (code) VALUES (?)", ("a\0b",))
            writer.commit()
        self.assertEqual(inspect_source(self.database)["table_counts"]["audit_refusals"], 1)
        with self.assertRaisesRegex(ValueError, "cannot be represented"):
            inspect_source(self.database, postgres=True)

    def test_concurrent_wal_commit_cannot_mix_table_generations(self):
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO audit_refusals (code) VALUES ('before')")
            writer.commit()
            before = inspect_source(self.database, postgres=True)
            self.assertEqual(before["table_counts"]["audit_refusals"], 1)
            committed = False

            def during_snapshot(table, _names, _kinds):
                nonlocal committed
                if table == "audit_refusals":
                    writer.execute("INSERT INTO audit_refusals (code) VALUES ('after')")
                    writer.commit()
                    committed = True
                return nullcontext()

            captured = inspect_source(self.database, postgres=True, copy_sink=during_snapshot)
            self.assertTrue(committed)
            self.assertEqual(captured, before)
            after = inspect_source(self.database, postgres=True)
            self.assertEqual(after["table_counts"]["audit_refusals"], 2)
            self.assertNotEqual(after["source_rows_sha256"], before["source_rows_sha256"])
            self.assertNotEqual(after["postgres_copy"]["tables"]["audit_refusals"]["sha256"],
                                before["postgres_copy"]["tables"]["audit_refusals"]["sha256"])

    def test_refuses_missing_file_without_creating_it(self):
        missing = self.database.with_name("missing.sqlite")
        with self.assertRaises(sqlite3.OperationalError):
            inspect_source(missing)
        self.assertFalse(missing.exists())
