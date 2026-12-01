from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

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

    def test_read_only_confirmation_distinguishes_pending_exact_and_conflicting_receipts(self):
        store = SQLiteRollback(self.path)
        before = store.read()
        self.assertIsNone(store.confirm(self.plan, self.receipt, expected_receipt="import-1"))
        self.assertEqual(store.read(), before)
        committed = self.apply()
        self.assertEqual(store.confirm(self.plan, self.receipt, expected_receipt="import-1"), committed)
        with sqlite3.connect(self.path) as sql:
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
        with sqlite3.connect(self.path) as sql:
            sql.execute("CREATE TRIGGER interrupt BEFORE INSERT ON rollback_receipt "
                        "BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture interruption"):
            self.apply()
        self.assertEqual(SQLiteRollback(self.path).read(), before)
        with sqlite3.connect(self.path) as sql:
            sql.execute("DROP TRIGGER interrupt")
        self.assertEqual(self.apply(), self.apply())


    def test_replay_refuses_inconsistent_projection_after_restore(self):
        committed = self.apply()
        restored = self.plan.additions[0]
        with sqlite3.connect(self.path) as sql:
            sql.execute("INSERT INTO projected VALUES (?, ?, ?)",
                        (encode(asdict(restored.key)), encode(asdict(restored)), "import-1"))
        with self.assertRaisesRegex(ValueError, "still owns projection rows"):
            self.apply()
        with sqlite3.connect(self.path) as sql:
            sql.execute("UPDATE projected SET created_by = ? WHERE id = ?",
                        ("import-2", encode(asdict(restored.key))))
        self.assertEqual(self.apply(), committed)
        state = self.store.read()
        self.assertIn(ProjectedRow(restored, "import-2"), state.rows)
