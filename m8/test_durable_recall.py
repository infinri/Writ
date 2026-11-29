from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from durable_recall import SQLiteRecall
from projection_fixture import Projection, projected_advisory_walk
from recall_fixture import Consent, Edge, GraphUnavailable, Memory, Provenance, Scope, Walk


SCOPE = Scope("test", "recall")
STORE = "store-generation-1"
EVIDENCE = Provenance("fixture", "sha256:" + "a" * 64, 1)


def memory(name="first", revision=1, until=20):
    text = f"payload {name} at revision {revision}"
    return Memory(
        Consent(SCOPE, f"{name}-{revision}", "person", name, revision, EVIDENCE,
                sha256(text.encode()).hexdigest(), 1, 40),
        text, until,
    )


class SQLiteRecallTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "recall.sqlite"
        self.store = SQLiteRecall.create(self.path, SCOPE, STORE)

    def reopen(self):
        return SQLiteRecall(self.path, SCOPE, STORE)

    def test_reopen_has_exact_head_and_edge_then_rejects_old_projection_after_revocation(self):
        first, second = memory(), memory("second")
        edge = Edge(SCOPE, "first", 1, "second", 1, "related-to", EVIDENCE)
        self.store.reconcile(0, [first, second], [edge])
        view = self.reopen().read_view(SCOPE, 8)
        self.assertEqual(view.binding.revision, 1)
        self.assertTrue(view.has_edge(edge))
        projection = Projection(view.binding, Walk((first, second), (edge,), False))

        class StaleGraph:
            def read(self, scope, origin, at, **budget):
                return projection

        self.reopen().revoke(1, second.consent.consent_id, 7)
        fresh = self.reopen().read_view(SCOPE, 8)
        self.assertEqual(fresh.binding.revision, 2)
        self.assertEqual(fresh.get("first"), first)
        self.assertIsNone(fresh.get("second"))
        self.assertFalse(fresh.has_edge(edge))
        observation = projected_advisory_walk(
            StaleGraph(), self.reopen(), SCOPE, "first", 8,
            max_depth=1, max_nodes=2, max_edges=1,
        )
        self.assertFalse(observation.available)

    def test_retention_and_deletion_commit_with_receipts_and_survive_reopen(self):
        first, other = memory(), memory("other", until=25)
        edge = Edge(SCOPE, "first", 1, "other", 1, "derived-from", EVIDENCE)
        self.store.reconcile(0, [first, other], [edge])
        retention = self.reopen().preview_retention(20)
        self.assertEqual(retention.report.removed_revisions, 1)
        self.assertEqual(retention.report.removed_edges, 1)
        receipt = self.store.apply_cleanup(retention)
        self.assertEqual(receipt, self.reopen().apply_cleanup(retention))
        self.assertIsNone(self.reopen().read_view(SCOPE, 2).get("first"))
        self.store.reconcile(2, [memory(revision=2, until=29)])
        self.assertEqual(receipt, self.reopen().apply_cleanup(retention))
        self.assertEqual(self.reopen().read_view(SCOPE, 21).binding.revision, 3)
        plan = self.store.preview_deletion("first")
        receipt = self.reopen().apply_cleanup(plan)
        self.assertEqual(receipt, self.reopen().apply_cleanup(plan))
        with self.assertRaisesRegex(ValueError, "deleted memory"):
            self.reopen().reconcile(4, [memory(revision=3, until=31)])
        with sqlite3.connect(self.path) as sql:
            raw, = sql.execute("SELECT state FROM recall_state").fetchone()
        self.assertNotIn(first.text, raw)
        self.assertNotIn(memory(revision=2, until=29).text, raw)
        self.assertIn(other.text, raw)

    def test_exact_import_and_revocation_replays_preserve_the_durable_view_revision(self):
        first, other = memory(), memory("other")
        edge = Edge(SCOPE, "first", 1, "other", 1, "derived-from", EVIDENCE)
        self.store.reconcile(0, [first, other], [edge])
        self.reopen().reconcile(1, [other, first], [edge])
        self.assertEqual(self.reopen().read_view(SCOPE, 8).binding.revision, 1)

        self.store.revoke(1, first.consent.consent_id, 7)
        self.reopen().revoke(2, first.consent.consent_id, 7)
        view = self.reopen().read_view(SCOPE, 8)
        self.assertEqual(view.binding.revision, 2)
        self.assertIsNone(view.get("first"))
        self.assertFalse(view.has_edge(edge))

    def test_write_rollback_preserves_visibility_and_preview(self):
        first = memory()
        self.store.reconcile(0, [first])
        plan = self.store.preview_deletion("first")
        with sqlite3.connect(self.path) as sql:
            sql.execute("CREATE TRIGGER block_write BEFORE UPDATE ON recall_state "
                        "BEGIN SELECT RAISE(ABORT, 'test rollback'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.apply_cleanup(plan)
        view = self.reopen().read_view(SCOPE, 8)
        self.assertEqual(view.binding.revision, 1)
        self.assertEqual(view.get("first"), first)
        with sqlite3.connect(self.path) as sql:
            sql.execute("DROP TRIGGER block_write")
        self.assertEqual(self.store.apply_cleanup(plan).committed_revision, 2)

    def test_concurrent_writers_serialize_and_reject_stale_expected_revision(self):
        start = Barrier(2)

        def write(name):
            candidate = self.reopen()
            start.wait(timeout=5)
            try:
                candidate.reconcile(0, [memory(name)])
            except ValueError as error:
                self.assertEqual(str(error), "Recall revision changed")
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, ("first", "second")))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(self.reopen().read_view(SCOPE, 8).binding.revision, 1)

    def test_refuses_wrong_scope_generation_or_corrupted_row(self):
        with self.assertRaises(FileExistsError):
            SQLiteRecall.create(self.path, SCOPE, STORE)
        for scope, store_id in ((Scope("other", "recall"), STORE), (SCOPE, "restored")):
            with self.assertRaises(GraphUnavailable):
                SQLiteRecall(self.path, scope, store_id).read_view(scope, 8)
        with sqlite3.connect(self.path) as sql:
            sql.execute("UPDATE recall_state SET revision = 1")
        with self.assertRaises(GraphUnavailable):
            self.reopen().read_view(SCOPE, 8)
        with sqlite3.connect(self.path) as sql:
            sql.execute("UPDATE recall_state SET revision = 0, state = '{}'")
        with self.assertRaises(GraphUnavailable):
            self.reopen().read_view(SCOPE, 8)
