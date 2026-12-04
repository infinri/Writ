from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from durable_rollback import SQLiteRollback, encode
from reconciliation import ImportReceipt, ProjectedRow, RollbackState, plan_digest, reconcile_export


class DurableRollbackTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "migration.sqlite"
        commit = "a" * 40
        raw = json.dumps({
            "source_commit": commit,
            "records": [
                {"id": key, "kind": "doctrine", "tenant": "t", "project": "p"}
                for key in ("first", "second")
            ],
            "relationships": [{"type": "SUPPORTS", "source": "first", "target": "second"}],
        }).encode()
        self.raw = raw
        source = {"source_commit": commit, "source_digest": sha256(raw).hexdigest(),
                  "tenant": "t", "project": "p"}
        prior = reconcile_export(raw, existing=(), **source).additions[0]
        self.plan = reconcile_export(raw, existing=(prior,), **source)
        self.receipt = ImportReceipt("import-1", plan_digest(self.plan), self.plan.additions)
        self.prior_row = ProjectedRow(prior, None)
        rows = (self.prior_row, *(ProjectedRow(row, "import-1") for row in self.plan.additions))
        self.store = SQLiteRollback.create(self.path, RollbackState("t", "p", rows))

    def apply(self):
        return SQLiteRollback(self.path).apply(self.plan, self.receipt, expected_receipt="import-1")

    def test_reviewed_import_commits_a_receipt_and_rolls_back_after_reopen(self):
        destination = self.path.with_name("import.sqlite")
        original = RollbackState("t", "p", (self.prior_row,))
        store = SQLiteRollback.create(destination, original)
        binding = {"receipt_id": "import-1", "expected_plan_sha256": plan_digest(self.plan)}
        with self.assertRaisesRegex(ValueError, "reviewed source"):
            store.apply_import(self.raw + b" ", self.plan, **binding)
        self.assertEqual(store.read(), original)
        receipt = store.apply_import(self.raw, self.plan, **binding)
        self.assertEqual(receipt, self.receipt)
        reopened = SQLiteRollback(destination)
        self.assertEqual(reopened.apply_import(self.raw, self.plan, **binding), receipt)
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("UPDATE import_receipt SET plan = ?", ("f" * 64,))
        with self.assertRaisesRegex(ValueError, "differs from durable import binding"):
            reopened.apply(self.plan, receipt, expected_receipt="import-1")
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("UPDATE import_receipt SET plan = ?", (receipt.plan_sha256,))
        self.assertEqual(reopened.apply(self.plan, receipt, expected_receipt="import-1").removed,
                         self.plan.rollback_removals)
        with self.assertRaisesRegex(ValueError, "already been rolled back"):
            reopened.apply_import(self.raw, self.plan, **binding)
        with self.assertRaisesRegex(ValueError, "already been rolled back"):
            reopened.confirm_import(self.plan, **binding)
        self.assertEqual(reopened.read().rows, original.rows)

    def test_read_only_import_confirmation_distinguishes_absent_committed_and_changed_state(self):
        destination = self.path.with_name("import-confirm.sqlite")
        original = RollbackState("t", "p", (self.prior_row,))
        store = SQLiteRollback.create(destination, original)
        binding = {"receipt_id": "import-1", "expected_plan_sha256": plan_digest(self.plan)}
        self.assertIsNone(store.confirm_import(self.plan, **binding))
        self.assertEqual(store.read(), original)
        with self.assertRaisesRegex(ValueError, "already present in the projection"):
            self.store.confirm_import(self.plan, **binding)

        receipt = store.apply_import(self.raw, self.plan, **binding)
        reopened = SQLiteRollback(destination)
        self.assertEqual(reopened.confirm_import(self.plan, **binding), receipt)
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("UPDATE import_receipt SET plan = ?", ("f" * 64,))
        with self.assertRaisesRegex(ValueError, "different reviewed plan"):
            reopened.confirm_import(self.plan, **binding)
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("UPDATE import_receipt SET plan = ?", (receipt.plan_sha256,))
            sql.execute("UPDATE projected SET created_by = NULL WHERE created_by = ?", ("import-1",))
        with self.assertRaisesRegex(ValueError, "projection differs from committed additions"):
            reopened.confirm_import(self.plan, **binding)

    def test_reconnect_classifies_exact_migration_outcome_without_source_replay(self):
        destination = self.path.with_name("migration-outcome.sqlite")
        original = RollbackState("t", "p", (self.prior_row,))
        store = SQLiteRollback.create(destination, original)
        binding = {"receipt_id": "import-1", "expected_plan_sha256": plan_digest(self.plan)}

        self.assertIsNone(SQLiteRollback(destination).read_outcome(self.plan, **binding))
        receipt = store.apply_import(self.raw, self.plan, **binding)
        self.assertEqual(SQLiteRollback(destination).read_outcome(self.plan, **binding), receipt)
        rollback = store.apply(self.plan, receipt, expected_receipt="import-1")
        self.assertEqual(SQLiteRollback(destination).read_outcome(self.plan, **binding), rollback)

        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("UPDATE import_receipt SET plan = ?", ("f" * 64,))
        with self.assertRaisesRegex(ValueError, "differs from durable import binding"):
            SQLiteRollback(destination).read_outcome(self.plan, **binding)

    def test_outcome_supports_legacy_rollback_from_external_import_receipt(self):
        binding = {"receipt_id": "import-1", "expected_plan_sha256": plan_digest(self.plan)}
        with self.assertRaisesRegex(ValueError, "already present in the projection"):
            self.store.read_outcome(self.plan, **binding)
        rollback = self.apply()
        self.assertEqual(SQLiteRollback(self.path).read_outcome(self.plan, **binding), rollback)

    def test_import_checks_the_before_state_and_rolls_back_on_receipt_write_failure(self):
        destination = self.path.with_name("import.sqlite")
        empty = RollbackState("t", "p", ())
        store = SQLiteRollback.create(destination, empty)
        digest = plan_digest(self.plan)
        with self.assertRaisesRegex(ValueError, "projection has changed"):
            store.apply_import(self.raw, self.plan, receipt_id="import-1", expected_plan_sha256=digest)
        self.assertEqual(store.read(), empty)
        destination = self.path.with_name("import-retry.sqlite")
        original = RollbackState("t", "p", (self.prior_row,))
        store = SQLiteRollback.create(destination, original)
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("CREATE TABLE import_receipt (id TEXT PRIMARY KEY, plan TEXT NOT NULL) STRICT")
            sql.execute("CREATE TRIGGER interrupt_import BEFORE INSERT ON import_receipt "
                        "BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture interruption"):
            store.apply_import(self.raw, self.plan, receipt_id="import-1", expected_plan_sha256=digest)
        self.assertEqual(SQLiteRollback(destination).read(), original)
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("DROP TRIGGER interrupt_import")
        self.assertEqual(store.apply_import(self.raw, self.plan, receipt_id="import-1",
                                            expected_plan_sha256=digest), self.receipt)

    def test_failed_initialization_leaves_path_available_for_retry(self):
        destination = self.path.with_name("retry.sqlite")
        original = self.store.read()
        bad_row = replace(self.prior_row, created_by_receipt=object())
        invalid = replace(original, rows=(bad_row,))
        with self.assertRaises(sqlite3.ProgrammingError):
            SQLiteRollback.create(destination, invalid)
        self.assertFalse(destination.exists())
        self.assertEqual(SQLiteRollback.create(destination, original).read(), original)
        with self.assertRaises(FileExistsError):
            SQLiteRollback.create(destination, replace(original, rows=()))
        self.assertEqual(SQLiteRollback(destination).read(), original)

    def test_initialization_syncs_the_directory_after_publishing(self):
        destination = self.path.with_name("published.sqlite")
        original = self.store.read()
        sync = os.fsync

        def sync_published_directory(descriptor):
            self.assertTrue(stat.S_ISDIR(os.fstat(descriptor).st_mode))
            self.assertEqual(SQLiteRollback(destination).read(), original)
            sync(descriptor)

        with patch("durable_rollback.os.fsync", side_effect=sync_published_directory) as fsync:
            self.assertEqual(SQLiteRollback.create(destination, original).read(), original)
        fsync.assert_called_once()

    def test_read_only_confirmation_distinguishes_pending_exact_and_conflicting_receipts(self):
        store = SQLiteRollback(self.path)
        before = store.read()
        self.assertIsNone(store.confirm(self.plan, self.receipt, expected_receipt="import-1"))
        self.assertEqual(store.read(), before)
        committed = self.apply()
        self.assertEqual(store.confirm(self.plan, self.receipt, expected_receipt="import-1"), committed)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("UPDATE rollback_receipt SET plan = ?", ("b" * 64,))
        with self.assertRaisesRegex(ValueError, "stored rollback receipt differs"):
            store.confirm(self.plan, self.receipt, expected_receipt="import-1")

    def test_concurrent_retry_returns_one_durable_receipt(self):
        start = Barrier(2)

        def apply(_):
            start.wait(timeout=5)
            return self.apply()

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(apply, range(2)))
        self.assertEqual(receipts[0], receipts[1])
        self.assertEqual(receipts[0].removed, self.plan.rollback_removals)
        state = SQLiteRollback(self.path).read()
        self.assertEqual(state.rows, (self.prior_row,))
        self.assertEqual(state.receipts, (receipts[0],))

    def test_receipt_write_failure_restores_rows_and_allows_retry(self):
        before = self.store.read()
        with self.assertRaisesRegex(ValueError, "reviewed reconciliation"):
            self.store.apply(self.plan, replace(self.receipt, plan_sha256="b" * 64),
                             expected_receipt="import-1")
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("CREATE TRIGGER interrupt BEFORE INSERT ON rollback_receipt "
                        "BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture interruption"):
            self.apply()
        self.assertEqual(SQLiteRollback(self.path).read(), before)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("DROP TRIGGER interrupt")
        self.assertEqual(self.apply(), self.apply())


    def test_replay_refuses_inconsistent_projection_after_restore(self):
        committed = self.apply()
        restored = self.plan.additions[0]
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("INSERT INTO projected VALUES (?, ?, ?)",
                        (encode(asdict(restored.key)), encode(asdict(restored)), "import-1"))
        with self.assertRaisesRegex(ValueError, "still owns projection rows"):
            self.apply()
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("UPDATE projected SET created_by = ? WHERE id = ?",
                        ("import-2", encode(asdict(restored.key))))
        self.assertEqual(self.apply(), committed)
        state = self.store.read()
        self.assertIn(ProjectedRow(restored, "import-2"), state.rows)


    def test_ignored_import_receipt_rolls_back_the_new_projection(self):
        destination = self.path.with_name("ignored-import.sqlite")
        original = RollbackState("t", "p", (self.prior_row,))
        store = SQLiteRollback.create(destination, original)
        binding = {"receipt_id": "import-1", "expected_plan_sha256": plan_digest(self.plan)}
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.executescript("""
                CREATE TABLE import_receipt (id TEXT PRIMARY KEY, plan TEXT NOT NULL) STRICT;
                CREATE TRIGGER ignore_import BEFORE INSERT ON import_receipt
                BEGIN SELECT RAISE(IGNORE); END;
            """)
        with self.assertRaisesRegex(ValueError, "import receipt did not persist"):
            store.apply_import(self.raw, self.plan, **binding)
        self.assertEqual(store.read(), original)
        self.assertIsNone(store.read_outcome(self.plan, **binding))
        with closing(sqlite3.connect(destination)) as sql, sql:
            sql.execute("DROP TRIGGER ignore_import")
        self.assertEqual(store.apply_import(self.raw, self.plan, **binding), self.receipt)

    def test_ignored_rollback_receipt_restores_rows_and_allows_retry(self):
        original = self.store.read()
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("CREATE TRIGGER ignore_rollback BEFORE INSERT ON rollback_receipt "
                        "BEGIN SELECT RAISE(IGNORE); END")
        with self.assertRaisesRegex(ValueError, "rollback receipt did not persist"):
            self.apply()
        self.assertEqual(self.store.read(), original)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("DROP TRIGGER ignore_rollback")
        self.assertEqual(self.apply(), self.apply())
