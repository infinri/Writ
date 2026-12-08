from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from durable_recall import SQLiteRecall
from projection_fixture import Projection, ViewBinding, projected_advisory_walk
from projection_snapshot import ProjectionLimitExceeded, ProjectionNode
from recall_fixture import Consent, DeletionReport, Edge, GraphUnavailable, Memory, Provenance, Scope, Walk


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

    def stage_copy(self):
        candidate = self.path.with_name("restore.sqlite")
        with closing(sqlite3.connect(self.path)) as source, closing(sqlite3.connect(candidate)) as dest:
            source.backup(dest)
        return SQLiteRecall(candidate, SCOPE, STORE)

    def test_inspection_returns_only_current_visible_provenance_at_the_pinned_scope(self):
        self.store.reconcile(0, [memory(), memory(revision=2)])
        def inspect(name, at):
            return self.reopen().inspect_memory(SCOPE, name, at, max_state_bytes=32768)
        record = inspect("first", 5)
        self.assertEqual(record["binding"]["revision"], 1)
        self.assertEqual(record["memory"], {
            "id": "first", "revision": 2, "provenance": {"source_id": "fixture",
                "evidence_sha256": "sha256:" + "a" * 64, "observed_at": 1},
            "confidence": None, "consent": {"id": "first-2", "status": "active",
                                           "granted_at": 1, "expires_at": 40}, "retained_until": 20,
        })
        self.assertTrue(record["advisory"])
        self.assertEqual(inspect("first", 20), inspect("missing", 20))
        self.store.revoke(1, "first-2", 7)
        self.assertEqual(inspect("first", 7), inspect("missing", 7))
        with self.assertRaises(ValueError):
            self.store.inspect_memory(Scope("other", "recall"), "first", 5, max_state_bytes=32768)
        with self.assertRaises(GraphUnavailable):
            self.store.inspect_memory(SCOPE, "first", 5, max_state_bytes=1)

    def test_search_returns_only_current_consent_visible_scoped_identifiers(self):
        self.store.reconcile(0, [memory("match-a"), memory("match-b"),
                                 memory("match-b", revision=2, until=4), memory("other")])
        def search(at, limit=5):
            return self.reopen().search_memory_ids(SCOPE, at, "MATCH", limit, 32768)["memories"]
        self.assertEqual(search(3, 1), [{"id": "match-a"}])
        self.assertEqual(search(3), [{"id": "match-a"}, {"id": "match-b"}])
        self.assertEqual(search(4), [{"id": "match-a"}])
        self.store.revoke(1, "match-a-1", 7)
        self.assertEqual(search(7), [])
        self.store.apply_cleanup(self.store.preview_retention(7))
        self.assertEqual(search(3), [])
        with self.assertRaises(ValueError):
            self.reopen().search_memory_ids(Scope("foreign", "project"), 3, "match", 2, 32768)
        with self.assertRaises(GraphUnavailable):
            self.reopen().search_memory_ids(SCOPE, 3, "match", 2, 1)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE recall_state SET state_sha256=?", ("0" * 64,))
        with self.assertRaises(GraphUnavailable):
            search(3)

    def test_committed_source_purge_marks_matching_revision_and_keeps_content(self):
        from reconcile_source import reconcile
        policy = self.path.with_name("knowledge.sqlite")
        imported = "import/sha256:" + "1" * 64
        origin = replace(EVIDENCE, source_id=imported)
        first, other, future = memory(), memory("other"), memory("later")
        first = replace(first, consent=replace(first.consent, evidence=origin))
        future = replace(future, consent=replace(future.consent, evidence=replace(origin, observed_at=8)))
        removed = Edge(SCOPE, "first", 1, "other", 1, "supports", origin)
        alternate = replace(removed, evidence=EVIDENCE)
        renewed = replace(removed, evidence=replace(origin, observed_at=8))
        self.store.reconcile(0, [first, other, future], [removed, alternate, renewed])
        before = self.reopen().projection_snapshot(ViewBinding(SCOPE, STORE, 1), 9, max_nodes=5, max_edges=5)
        self.assertEqual(set(before.edges), {removed, alternate, renewed})
        with closing(sqlite3.connect(policy, isolation_level=None)) as source:
            source.executescript("""PRAGMA application_id=1464553521;
                CREATE TABLE knowledge_purge_receipts(tenant,project,purge_id,source_kind,source,
                  prior_revision,prior_digest,checkpoint_revision,checkpoint_digest,generation,committed_at);
                CREATE TABLE knowledge_purge_members(tenant,project,purge_id,source_ref,digest,exclusive);""")
            apply = lambda: reconcile(self.reopen(), SCOPE, policy, "issued", 131072)
            with self.assertRaises(GraphUnavailable):
                apply()
            source.execute("INSERT INTO knowledge_purge_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (SCOPE.tenant, "another", "issued", "import", "design", 1, "sha256:"+"b"*64,
                            2, "sha256:"+"c"*64, 2, 7))
            with self.assertRaises(GraphUnavailable):
                apply()
            source.execute("UPDATE knowledge_purge_receipts SET project=?", (SCOPE.project,))
            source.execute("INSERT INTO knowledge_purge_members VALUES(?,?,?,?,?,0)",
                           (SCOPE.tenant, SCOPE.project, "issued", imported, EVIDENCE.evidence_sha256))
            with self.assertRaises(GraphUnavailable):
                reconcile(self.reopen(), SCOPE, policy, "issued", 1)
            receipt = apply()
            self.assertEqual(receipt.binding.revision, 2)
            projected = self.reopen().projection_snapshot(receipt.binding, 9, max_nodes=5, max_edges=5)
            self.assertEqual(set(projected.edges), {alternate, renewed})
            self.assertEqual(projected.nodes, before.nodes)
            visible = self.reopen().read_view(SCOPE, 9)
            self.assertFalse(visible.has_edge(removed))
            self.assertTrue(visible.has_edge(alternate))
            self.assertTrue(visible.has_edge(renewed))
            with self.assertRaises(ValueError):
                self.reopen().reconcile(2, [], [removed], operation_id="stale-edge")
            self.assertIsNone(self.reopen().read_operation_receipt("stale-edge"))
            records = self.reopen().list_memories(SCOPE, 9, limit=10, max_state_bytes=131072)["memories"]
            self.assertEqual([row["id"] for row in records if row.get("review_status") == "needs_review"], ["first"])
            # A new revision has its own evidence. The old review cannot silently apply to it.
            self.store.reconcile(2, [memory(revision=2)])
            self.assertEqual(apply(), receipt)
            self.assertNotIn("review_status", self.reopen().inspect_memory(
                SCOPE, "first", 9, max_state_bytes=131072)["memory"])
            checkpoint = self.store.restore_checkpoint()
            source.execute("UPDATE knowledge_purge_members SET exclusive=1")
            with self.assertRaises(ValueError):
                apply()
            self.assertEqual(self.store.restore_checkpoint(), checkpoint)
            self.assertEqual(self.reopen().read_view(SCOPE, 9).get("first").text, memory(revision=2).text)

    def test_sweep_erases_consent_expiry_and_withdrawal_before_retention(self):
        first = memory()
        ending = replace(first, consent=replace(first.consent, expires_at=6))
        other = memory("second")
        relationship = Edge(SCOPE, "first", 1, "second", 1, "supports", other.consent.evidence)
        self.store.reconcile(0, [ending, other], [relationship])
        self.store.revoke(1, other.consent.consent_id, 7)
        self.assertEqual(self.store.preview_retention(5).report.removed_revisions, 0)
        first_sweep = self.store.preview_retention(6)
        self.assertEqual((first_sweep.report.removed_revisions, first_sweep.report.removed_edges), (1, 1))
        self.store.apply_cleanup(first_sweep, operation_id="expiry")
        second_sweep = self.reopen().preview_retention(7)
        self.assertEqual(second_sweep.report.removed_revisions, 1)
        receipt = self.store.apply_cleanup(second_sweep, operation_id="withdrawn")
        self.assertEqual(self.reopen().apply_cleanup(second_sweep, operation_id="withdrawn"), receipt)
        with sqlite3.connect(self.path) as db:
            raw, = db.execute("SELECT state FROM recall_state").fetchone()
        image = json.loads(raw)
        self.assertEqual(image["memories"], [])
        self.assertEqual(len(image["expired"]), 2)
        self.assertEqual(image["edges"], [])
        self.reopen().reconcile(receipt.binding.revision, [ending, other])
        self.assertIsNone(self.reopen().inspect_memory(SCOPE, "first", 5, max_state_bytes=32768)["memory"])

    def test_confidence_is_immutable_and_bound_to_replay_and_source(self):
        item = memory()
        receipt = self.store.reconcile(0, [item], operation_id="import")
        with sqlite3.connect(self.path) as db:
            raw, = db.execute("SELECT state FROM recall_state").fetchone()
        self.assertNotIn("confidence", raw)
        self.assertEqual(receipt, self.reopen().reconcile(0, [item], operation_id="import"))
        changed = replace(item, consent=replace(item.consent, confidence_basis_points=10000))
        with self.assertRaises(ValueError):
            self.store.reconcile(0, [changed], operation_id="import")
        with self.assertRaises(ValueError):
            self.store.reconcile(1, [changed])
        for invalid in (-1, 10001, True, 0.5):
            with self.assertRaises(ValueError):
                replace(item.consent, confidence_basis_points=invalid)

    def test_list_is_bounded_continues_at_current_visibility_and_refuses_stale_revisions(self):
        self.store.reconcile(0, [memory("delta"), memory("alpha"), memory("bravo", until=3),
                                 memory("charlie"), memory("bravo", revision=2, until=4)])
        def page(at, **kwargs):
            return self.reopen().list_memories(SCOPE, at, max_state_bytes=32768, limit=1, **kwargs)
        first = page(3)
        self.assertEqual([row["id"] for row in first["memories"]], ["alpha"])
        second = page(4, after=first["next_after"], expected_revision=first["binding"]["revision"])
        self.assertEqual(second["memories"][0]["id"], "charlie")
        self.assertEqual(page(4, after=second["next_after"], expected_revision=1)["next_after"], None)
        with self.assertRaises(ValueError):
            page(4, after="alpha")
        self.store.revoke(1, "charlie-1", 5)
        with self.assertRaises(GraphUnavailable):
            page(5, after="alpha", expected_revision=1)
        with self.assertRaises(GraphUnavailable):
            self.store.list_memories(SCOPE, 5, limit=1, max_state_bytes=1)
        for invalid in (0, 201, True):
            with self.assertRaises(ValueError):
                self.store.list_memories(SCOPE, 5, limit=invalid, max_state_bytes=32768)

    def test_local_inspection_command_readback_and_scope_refusal(self):
        now = int(time.time())
        item = memory(until=now + 600)
        item = replace(item, consent=replace(item.consent, expires_at=now + 600, confidence_basis_points=0))
        self.store.reconcile(0, [item])
        command = [sys.executable, "-B", str(Path(__file__).with_name("inspect_memory.py")), str(self.path),
                   SCOPE.tenant, SCOPE.project, STORE, "32768", "first"]
        def run(args):
            return subprocess.run(args, text=True, capture_output=True, check=False)
        result = run(command)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["memory"]["id"], "first")
        report = json.loads(result.stdout)["memory"]
        self.assertEqual(report["confidence"], {"basis_points": 0, "source": report["provenance"]})
        self.assertNotIn(item.text, result.stdout)
        listed = run(command[:-1] + ["--list", "200"])
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)["memories"], [report])
        self.store.revoke(1, "first-1", now)
        self.assertIsNone(json.loads(run(command).stdout)["memory"])
        command[5] = "unrelated"
        result = run(command)
        self.assertEqual((result.returncode, json.loads(result.stdout)), (1, {"error": "inspection_unavailable"}))

    def test_projection_snapshot_exports_only_exact_heads_and_eligible_edges(self):
        first, second, future = memory(), memory("second", until=12), memory("future")
        future = replace(future, consent=replace(future.consent, granted_at=14))
        old_edge = Edge(SCOPE, "first", 1, "second", 1, "supports", EVIDENCE)
        self.store.reconcile(0, [first, second, future], [old_edge])
        old_binding = ViewBinding(SCOPE, STORE, 1)
        successor = memory(revision=2)
        edge = replace(old_edge, origin_revision=2, evidence=replace(EVIDENCE, observed_at=8))
        ineligible = replace(edge, evidence=replace(EVIDENCE, observed_at=11))
        future_edge = replace(edge, target="future", evidence=replace(EVIDENCE, observed_at=14))
        self.store.reconcile(1, [successor], [ineligible, future_edge, edge])
        self.store.revoke(2, second.consent.consent_id, 10)

        adapter = self.reopen()
        binding = ViewBinding(SCOPE, STORE, 3)
        snapshot = adapter.projection_snapshot(binding, 8, max_nodes=3, max_edges=2)
        self.assertEqual(snapshot.binding, binding)
        self.assertEqual(snapshot.observed_at, 8)
        self.assertEqual(snapshot.nodes, (
            ProjectionNode("first", 2, 1, 20),
            ProjectionNode("future", 1, 14, 20),
            ProjectionNode("second", 1, 1, 10),
        ))
        self.assertEqual(snapshot.edges, (future_edge, edge))
        self.assertNotIn(first.text, repr(snapshot))

        later = adapter.projection_snapshot(binding, 10, max_nodes=2, max_edges=1)
        self.assertEqual(later.nodes, snapshot.nodes[:2])
        self.assertEqual(later.edges, (future_edge,))
        with self.assertRaisesRegex(GraphUnavailable, "authority has advanced"):
            adapter.projection_snapshot(old_binding, 8, max_nodes=3, max_edges=2)
        with self.assertRaisesRegex(GraphUnavailable, "different scope or generation"):
            adapter.projection_snapshot(replace(binding, store_id="old-store"), 8,
                                        max_nodes=3, max_edges=2)
        with self.assertRaisesRegex(ProjectionLimitExceeded, "node budget"):
            adapter.projection_snapshot(binding, 8, max_nodes=2, max_edges=2)
        with self.assertRaisesRegex(ProjectionLimitExceeded, "edge budget"):
            adapter.projection_snapshot(binding, 8, max_nodes=3, max_edges=1)

        adapter.apply_cleanup(adapter.preview_deletion("future"), operation_id="delete-future")
        current = replace(binding, revision=4)
        after_delete = adapter.projection_snapshot(current, 10, max_nodes=1, max_edges=0)
        self.assertEqual(after_delete.nodes, snapshot.nodes[:1])
        self.assertEqual(after_delete.edges, ())

    def test_restore_check_refuses_snapshots_older_than_current_deletion(self):
        first = memory()
        self.store.reconcile(0, [first], operation_id="first-import")
        current = self.store.restore_checkpoint()
        candidate = self.stage_copy()
        self.assertEqual(candidate.verify_restore_candidate(current), current)
        self.store.apply_cleanup(self.store.preview_deletion("first"), operation_id="delete-first")
        with self.assertRaisesRegex(GraphUnavailable, "differs from the current checkpoint"):
            candidate.verify_restore_candidate(self.reopen().restore_checkpoint())
        self.assertIsNone(self.reopen().read_view(SCOPE, 8).get("first"))
        candidate = self.stage_copy()
        self.assertEqual(candidate.verify_restore_candidate(self.reopen().restore_checkpoint()).binding.revision, 2)

    def test_restore_check_binds_receipt_only_commits_at_the_same_revision(self):
        first = memory()
        self.store.reconcile(0, [first])
        candidate = self.stage_copy()
        before = self.store.restore_checkpoint()
        self.assertEqual(candidate.verify_restore_candidate(before), before)
        self.store.reconcile(1, [first], operation_id="replay-first")
        after = self.reopen().restore_checkpoint()
        self.assertEqual(before.binding, after.binding)
        self.assertEqual(before.state_sha256, after.state_sha256)
        self.assertNotEqual(before.operations_sha256, after.operations_sha256)
        with self.assertRaisesRegex(GraphUnavailable, "differs from the current checkpoint"):
            candidate.verify_restore_candidate(after)

    def test_stage_backup_publishes_exact_scoped_state_and_operation_receipts(self):
        self.store.reconcile(0, [memory()], operation_id="import-first")
        checkpoint = self.store.restore_checkpoint()
        destination = self.path.with_name("coordinated-backup.sqlite")
        self.assertEqual(self.store.stage_backup(destination, checkpoint), checkpoint)
        candidate = SQLiteRecall(destination, SCOPE, STORE)
        self.assertEqual(candidate.verify_restore_candidate(checkpoint), checkpoint)
        self.assertEqual(candidate.read_operation_receipt("import-first"),
                         self.store.read_operation_receipt("import-first"))
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            self.store.stage_backup(destination, checkpoint)

    def test_stage_backup_does_not_publish_a_view_changed_by_receipt_only_commit(self):
        first = memory()
        self.store.reconcile(0, [first])
        before = self.store.restore_checkpoint()
        self.store.reconcile(1, [first], operation_id="replay-first")
        destination = self.path.with_name("stale-backup.sqlite")
        with self.assertRaisesRegex(GraphUnavailable, "differs from the current checkpoint"):
            self.store.stage_backup(destination, before)
        self.assertFalse(destination.exists())

    def test_stage_backup_refuses_busy_source_and_can_retry_after_lock_release(self):
        checkpoint = self.store.restore_checkpoint()
        destination = self.path.with_name("backup-after-lock.sqlite")
        with closing(sqlite3.connect(self.path)) as writer, writer:
            writer.execute("BEGIN EXCLUSIVE")
            with self.assertRaisesRegex(GraphUnavailable, "backup (source is busy|unavailable)"):
                self.store.stage_backup(destination, checkpoint)
            self.assertFalse(destination.exists())
        self.assertEqual(self.store.stage_backup(destination, checkpoint), checkpoint)

    def test_stage_backup_contains_committed_wal_records_without_target_sidecars(self):
        destination = self.path.with_name("backup-of-wal.sqlite")
        with closing(sqlite3.connect(self.path)) as wal_reader:
            self.assertEqual(wal_reader.execute("PRAGMA journal_mode = WAL").fetchone(), ("wal",))
            wal_reader.execute("BEGIN")
            self.assertEqual(wal_reader.execute("SELECT revision FROM recall_state").fetchone(), (0,))
            self.store.reconcile(0, [memory()], operation_id="import-first")
            self.assertTrue(Path(f"{self.path}-wal").exists())
            checkpoint = self.store.restore_checkpoint()
            self.store.stage_backup(destination, checkpoint)
            candidate = SQLiteRecall(destination, SCOPE, STORE)
            self.assertEqual(candidate.verify_restore_candidate(checkpoint), checkpoint)
            self.assertIsNotNone(candidate.read_operation_receipt("import-first"))
        self.assertEqual(list(destination.parent.glob(destination.name + "*")), [destination])

    def test_create_publishes_only_complete_store_and_preserves_existing_file(self):
        target = self.path.with_name("new.sqlite")
        with patch("durable_recall._encode", side_effect=ValueError("serialization failed")):
            with self.assertRaisesRegex(ValueError, "serialization failed"):
                SQLiteRecall.create(target, SCOPE, STORE)
        self.assertFalse(target.exists())
        SQLiteRecall.create(target, SCOPE, STORE)
        with self.assertRaises(FileExistsError):
            SQLiteRecall.create(target, SCOPE, "other-store")
        self.assertEqual(SQLiteRecall(target, SCOPE, STORE).read_view(SCOPE, 0).binding.revision, 0)

    def test_database_publication_preserves_and_refuses_existing_sqlite_sidecars(self):
        checkpoint = self.store.restore_checkpoint()
        for name, publish in (
            ("create", lambda path: SQLiteRecall.create(path, SCOPE, STORE)),
            ("backup", lambda path: self.store.stage_backup(path, checkpoint)),
        ):
            target = self.path.with_name(name + ".sqlite")
            for suffix in ("-journal", "-wal", "-shm"):
                with self.subTest(name=name, suffix=suffix):
                    sidecar = target.with_name(target.name + suffix)
                    sidecar.write_bytes(b"retained sidecar")
                    with self.assertRaisesRegex(FileExistsError, "existing SQLite sidecar"):
                        publish(target)
                    self.assertFalse(target.exists())
                    self.assertEqual(sidecar.read_bytes(), b"retained sidecar")
                    sidecar.unlink()

            sidecar = target.with_name(target.name + "-wal")
            sidecar.symlink_to("missing.sqlite-wal")
            with self.assertRaisesRegex(FileExistsError, "existing SQLite sidecar"):
                publish(target)
            self.assertFalse(target.exists())
            self.assertTrue(sidecar.is_symlink())
            sidecar.unlink()
            publish(target)
            self.assertEqual(SQLiteRecall(target, SCOPE, STORE).verify_restore_candidate(checkpoint), checkpoint)

    def test_create_syncs_published_directory_before_returning(self):
        target = self.path.with_name("new.sqlite")
        real_sync = os.fsync

        def check_published(fd):
            self.assertTrue(stat.S_ISDIR(os.fstat(fd).st_mode))
            self.assertEqual(SQLiteRecall(target, SCOPE, STORE).read_view(SCOPE, 0).binding.revision, 0)
            real_sync(fd)

        with patch("durable_recall.os.fsync", side_effect=check_published) as sync:
            SQLiteRecall.create(target, SCOPE, STORE)
        sync.assert_called_once()

    def test_create_can_recover_published_store_after_directory_sync_failure(self):
        target = self.path.with_name("new.sqlite")
        with patch("durable_recall.os.fsync", side_effect=OSError("directory sync failed")):
            with self.assertRaisesRegex(OSError, "directory sync failed"):
                SQLiteRecall.create(target, SCOPE, STORE)
        self.assertEqual(SQLiteRecall(target, SCOPE, STORE).read_view(SCOPE, 0).binding.revision, 0)
        with self.assertRaises(FileExistsError):
            SQLiteRecall.create(target, SCOPE, "other-store")

    def test_local_projection_binds_persisted_graph_and_rechecks_fresh_visibility(self):
        first, second = memory(), memory("second")
        edge = Edge(SCOPE, "first", 1, "second", 1, "related-to", EVIDENCE)
        self.store.reconcile(0, [first, second], [edge])
        projection, authority = self.reopen(), self.reopen()
        budget = {"max_depth": 1, "max_nodes": 2, "max_edges": 1}
        self.assertEqual(projection.read(SCOPE, "first", 8, **budget).binding.revision, 1)
        observation = projected_advisory_walk(projection, authority, SCOPE, "first", 8, **budget)
        self.assertTrue(observation.available)
        self.assertEqual(observation.result, Walk((first, second), (edge,), False))
        self.store.revoke(1, second.consent.consent_id, 7)
        self.assertEqual(projection.read(SCOPE, "first", 8, **budget).binding.revision, 2)
        observation = projected_advisory_walk(projection, authority, SCOPE, "first", 8, **budget)
        self.assertTrue(observation.available)
        self.assertEqual(observation.result, Walk((first,), (), False))
        with self.assertRaisesRegex(ValueError, "management scope"):
            projection.read(Scope("other", "recall"), "first", 8, **budget)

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
        with closing(sqlite3.connect(self.path)) as sql, sql:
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

    def test_deletion_inspection_reads_exact_durable_impact_and_stale_plan_is_refused(self):
        first, second, other = memory(), memory(revision=2, until=30), memory("other", until=30)
        edge = Edge(SCOPE, "other", 1, "first", 2, "derived-from", EVIDENCE)
        self.store.reconcile(0, [first, second, other], [edge])
        self.store.revoke(1, first.consent.consent_id, 7)
        self.store.apply_cleanup(self.store.preview_retention(20))
        preview = self.reopen().inspect_deletion("first")
        self.assertEqual(preview.impact, DeletionReport(1, 1, 2, 1, 1))
        self.assertEqual(preview.plan, self.store.preview_deletion("first"))
        self.assertEqual(preview.plan.revision, 3)
        self.store.revoke(3, other.consent.consent_id, 8)
        with self.assertRaisesRegex(ValueError, "preview is stale"):
            self.store.apply_cleanup(preview.plan)
        fresh = self.reopen().inspect_deletion("first")
        self.assertEqual(fresh.impact, preview.impact)
        self.assertEqual(self.store.apply_cleanup(fresh.plan).committed_revision, 5)
        self.assertEqual(self.reopen().inspect_deletion("first").impact, DeletionReport(0, 0, 0, 0, 0))

    def test_unadmitted_projection_does_not_open_store(self):
        budget = {"max_depth": 1, "max_nodes": 2, "max_edges": 1}
        with patch.object(self.store, "_connection") as connection:
            with self.assertRaisesRegex(ValueError, "management scope"):
                self.store.read(Scope("other", "recall"), "first", 8, **budget)
            with self.assertRaises(ValueError):
                self.store.read(SCOPE, "first", -1, **budget)
            connection.assert_not_called()

    def test_write_rollback_preserves_visibility_and_preview(self):
        first = memory()
        self.store.reconcile(0, [first])
        plan = self.store.preview_deletion("first")
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("CREATE TRIGGER block_write BEFORE UPDATE ON recall_state "
                        "BEGIN SELECT RAISE(ABORT, 'test rollback'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.apply_cleanup(plan)
        view = self.reopen().read_view(SCOPE, 8)
        self.assertEqual(view.binding.revision, 1)
        self.assertEqual(view.get("first"), first)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("DROP TRIGGER block_write")
        self.assertEqual(self.store.apply_cleanup(plan).committed_revision, 2)

    def test_ignored_state_and_receipt_statements_fail_the_entire_mutation(self):
        self.store.reconcile(0, operation_id="initialize")
        for statement, message in (
            ("UPDATE ON recall_state", "expected revision"),
            ("INSERT ON recall_operation", "operation receipt"),
        ):
            with self.subTest(statement=statement):
                with closing(sqlite3.connect(self.path)) as sql, sql:
                    sql.execute(f"CREATE TRIGGER ignore_write BEFORE {statement} "
                                "BEGIN SELECT RAISE(IGNORE); END")
                with self.assertRaisesRegex(GraphUnavailable, message):
                    self.reopen().reconcile(0, [memory()], operation_id="import")
                view = self.reopen().read_view(SCOPE, 8)
                self.assertEqual(view.binding.revision, 0)
                self.assertIsNone(view.get("first"))
                self.assertIsNone(self.reopen().read_operation_receipt("import"))
                with closing(sqlite3.connect(self.path)) as sql, sql:
                    sql.execute("DROP TRIGGER ignore_write")
        committed = self.reopen().reconcile(0, [memory()], operation_id="import")
        self.assertEqual(committed.binding.revision, 1)
        self.assertEqual(self.reopen().read_operation_receipt("import"), committed)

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

    def test_import_and_revocation_receipts_replay_across_reopen_and_new_revision(self):
        first = memory()
        imported = self.store.reconcile(0, [first], operation_id="import-1")
        revoked = self.reopen().revoke(1, first.consent.consent_id, 8, operation_id="revoke-1")
        self.assertEqual(self.reopen().read_operation_receipt("import-1"), imported)
        self.assertEqual(self.reopen().read_operation_receipt("revoke-1"), revoked)
        self.assertEqual(imported.binding.revision, 1)
        self.assertEqual(revoked.binding.revision, 2)
        self.assertEqual(self.reopen().reconcile(0, [first], operation_id="import-1"), imported)
        self.assertEqual(self.reopen().revoke(1, first.consent.consent_id, 8, operation_id="revoke-1"),
                         revoked)
        for request in (
            lambda: self.reopen().reconcile(0, [memory("other")], operation_id="import-1"),
            lambda: self.reopen().revoke(1, first.consent.consent_id, 9, operation_id="revoke-1"),
            lambda: self.reopen().revoke(1, first.consent.consent_id, 8, operation_id="import-1"),
        ):
            with self.assertRaisesRegex(ValueError, "different binding"):
                request()
        view = self.reopen().read_view(SCOPE, 9)
        self.assertIsNone(view.get("first"))
        self.assertEqual(view.binding.revision, 2)

    def test_keyed_no_op_uses_current_view_revision_including_zero(self):
        empty = self.store.reconcile(0, operation_id="empty")
        self.assertEqual(empty.binding.revision, 0)
        first = memory()
        self.store.reconcile(0, [first], operation_id="import")
        duplicate = self.store.reconcile(1, [first], operation_id="import-duplicate")
        self.assertEqual(duplicate.binding.revision, 1)
        revoked = self.store.revoke(1, first.consent.consent_id, 8, operation_id="revoke")
        duplicate_revocation = self.store.revoke(
            2, first.consent.consent_id, 8, operation_id="revoke-duplicate",
        )
        self.assertEqual(duplicate_revocation.binding, revoked.binding)
        self.assertEqual(self.reopen().reconcile(0, operation_id="empty"), empty)
        self.assertEqual(self.reopen().read_view(SCOPE, 9).binding.revision, 2)

    def test_receipt_readback_handles_legacy_and_unknown_operations(self):
        self.assertIsNone(self.reopen().read_operation_receipt("missing"))
        self.store.reconcile(0, [memory("first")], operation_id="import-1")
        self.assertIsNone(self.reopen().read_operation_receipt("missing"))

    def test_malformed_stored_receipt_is_unavailable_for_readback_and_retry(self):
        self.store.reconcile(0, [memory()], operation_id="import-1")
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("UPDATE recall_operation SET fingerprint = 'invalid'")
        with self.assertRaisesRegex(GraphUnavailable, "invalid stored Recall operation receipt"):
            self.reopen().read_operation_receipt("import-1")
        with self.assertRaisesRegex(GraphUnavailable, "invalid stored Recall operation receipt"):
            self.reopen().reconcile(0, [memory()], operation_id="import-1")

    def test_cleanup_receipts_recover_original_revision_after_later_changes(self):
        first, other = memory(), memory("other", until=25)
        self.store.reconcile(0, [first, other])
        retention = self.store.preview_retention(20)
        retained = self.store.apply_cleanup(retention, operation_id="retention")
        deletion = self.reopen().preview_deletion("other")
        deleted = self.reopen().apply_cleanup(deletion, operation_id="deletion")

        self.assertEqual(retained.binding.revision, 2)
        self.assertEqual(deleted.binding.revision, 3)
        self.assertEqual(self.reopen().read_operation_receipt("retention"), retained)
        self.assertEqual(self.reopen().read_operation_receipt("deletion"), deleted)
        self.assertEqual(self.reopen().apply_cleanup(retention, operation_id="retention"), retained)
        recovered = self.reopen().apply_cleanup(retention, operation_id="retention-recovery")
        self.assertEqual(recovered.binding, retained.binding)

        for changed in (deletion, replace(retention, at=21)):
            with self.assertRaisesRegex(ValueError, "different binding"):
                self.reopen().apply_cleanup(changed, operation_id="retention")
        with self.assertRaisesRegex(ValueError, "scope or store"):
            self.reopen().apply_cleanup(replace(retention, store_id="another"),
                                        operation_id="retention")
        view = self.reopen().read_view(SCOPE, 21)
        self.assertEqual(view.binding.revision, 3)
        self.assertIsNone(view.get("first"))
        self.assertIsNone(view.get("other"))

    def test_cleanup_receipt_insert_failure_rolls_back_deletion(self):
        first = memory()
        self.store.reconcile(0, [first], operation_id="import")
        deletion = self.store.preview_deletion("first")
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("CREATE TRIGGER block_receipt BEFORE INSERT ON recall_operation "
                        "BEGIN SELECT RAISE(ABORT, 'receipt failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "receipt failure"):
            self.reopen().apply_cleanup(deletion, operation_id="deletion")
        self.assertIsNone(self.reopen().read_operation_receipt("deletion"))
        self.assertEqual(self.reopen().read_view(SCOPE, 8).get("first"), first)
        self.assertEqual(self.reopen().preview_deletion("first"), deletion)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("DROP TRIGGER block_receipt")
        self.assertEqual(self.reopen().apply_cleanup(deletion, operation_id="deletion")
                         .binding.revision, 2)

    def test_operation_receipt_failure_does_not_apply_import(self):
        first = memory()
        self.store.reconcile(0, [first], operation_id="import-1")
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("CREATE TRIGGER block_receipt BEFORE INSERT ON recall_operation "
                        "BEGIN SELECT RAISE(ABORT, 'receipt failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "receipt failure"):
            self.reopen().reconcile(1, [memory("second")], operation_id="import-2")
        view = self.reopen().read_view(SCOPE, 8)
        self.assertEqual(view.binding.revision, 1)
        self.assertIsNone(view.get("second"))
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("DROP TRIGGER block_receipt")
        self.assertEqual(self.reopen().reconcile(1, [memory("second")],
                                                operation_id="import-2").binding.revision, 2)

    def test_refuses_wrong_scope_generation_or_corrupted_row(self):
        with self.assertRaises(FileExistsError):
            SQLiteRecall.create(self.path, SCOPE, STORE)
        for scope, store_id in ((Scope("other", "recall"), STORE), (SCOPE, "restored")):
            with self.assertRaises(GraphUnavailable):
                SQLiteRecall(self.path, scope, store_id).read_view(scope, 8)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("UPDATE recall_state SET revision = 1")
        with self.assertRaises(GraphUnavailable):
            self.reopen().read_view(SCOPE, 8)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("UPDATE recall_state SET revision = 0, state = '{}'")
        with self.assertRaises(GraphUnavailable):
            self.reopen().read_view(SCOPE, 8)
