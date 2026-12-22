"""Functional offline tests for restore staging and interruption."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from backup_fixture import inventory, sha256
from restore_workflow import (
    Destination, RestorePhase, VerificationReport, preview_restore, restore_recovery,
    restore_recovery_from_readback, review_restore, stage_restore, verify_staged_sqlite,
)
from test_install_fixture import FILES, PACKAGE_A, installation


class RestoreWorkflowTests(unittest.TestCase):
    def setUp(self):
        installed = installation("a", 1, 1, (1,), PACKAGE_A)
        self.identity = installed.identity
        self.raw = inventory(self.identity, FILES)
        self.destination = Destination(installed.scope, "staging-1", 1)

    def preview(self, destination=None):
        return preview_restore(
            self.raw, FILES, expected_identity=self.identity, expected_manifest_sha256=sha256(self.raw),
            destination=self.destination if destination is None else destination,
        )

    def test_preview_requires_exact_scope_and_schema(self):
        with self.assertRaisesRegex(ValueError, "differs from expected scope"):
            self.preview(replace(self.destination, scope=("another", "project")))
        with self.assertRaisesRegex(ValueError, "schema is incompatible"):
            self.preview(replace(self.destination, schema_epoch=2))
        other = self.preview(replace(self.destination, restore_target="stage-other"))
        self.assertNotEqual(other.binding, self.preview().binding)

    def test_full_workflow_requires_exact_stage_bytes_and_both_checks(self):
        preview = self.preview()
        with self.assertRaisesRegex(ValueError, "stored bytes"):
            stage_restore(preview, preview.binding, self.raw, FILES | {"audit.jsonl": b"wrong"})
        staged = stage_restore(preview, preview.binding, self.raw, FILES)
        for report in (VerificationReport(preview.binding, True, False),
                       VerificationReport(preview.binding, 1, True)):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "audit continuity"):
                review_restore(staged, report)
        with self.assertRaisesRegex(ValueError, "differs from staged plan"):
            review_restore(staged, VerificationReport("another-binding", True, True))
        self.assertIs(review_restore(staged, VerificationReport(preview.binding, True, True)).phase,
                      RestorePhase.REVIEW_READY)

    def test_staged_sqlite_checks_both_databases_and_leaves_audit_for_independent_check(self):
        with closing(sqlite3.connect(":memory:")) as database:
            database.executescript("""
                CREATE TABLE parent (id INTEGER PRIMARY KEY);
                CREATE TABLE child (parent_id INTEGER REFERENCES parent (id));
                INSERT INTO parent VALUES (1);
                INSERT INTO child VALUES (1);
            """)
            consistent = database.serialize()
            database.execute("INSERT INTO child VALUES (2)")
            orphan = database.serialize()

        def staged_files(ledger, snapshots):
            files = FILES | {"ledger.sqlite": ledger, "snapshots.sqlite": snapshots}
            raw = inventory(self.identity, files)
            preview = preview_restore(
                raw, files, expected_identity=self.identity, expected_manifest_sha256=sha256(raw),
                destination=self.destination,
            )
            staged = stage_restore(preview, preview.binding, raw, files)
            return staged, {"observed_destination": self.destination, "raw": raw, "files": files}

        staged, observed = staged_files(consistent, consistent)
        self.assertTrue(verify_staged_sqlite(staged, **observed))
        with self.assertRaisesRegex(ValueError, "audit continuity"):
            review_restore(staged, VerificationReport(staged.binding, True, False))
        with self.assertRaisesRegex(ValueError, "staged restore destination"):
            verify_staged_sqlite(staged, **(observed | {
                "observed_destination": replace(self.destination, restore_target="wrong-stage"),
            }))
        with self.assertRaisesRegex(ValueError, "stored bytes"):
            verify_staged_sqlite(staged, **(observed | {"files": FILES}))
        for ledger, snapshots in ((orphan, consistent), (consistent, orphan),
                                  (consistent, b"SQLite format 3\x00" + bytes(4096)),
                                  (consistent, b"")):
            with self.subTest(ledger_valid=ledger == consistent, snapshot_size=len(snapshots)):
                staged, observed = staged_files(ledger, snapshots)
                self.assertFalse(verify_staged_sqlite(staged, **observed))

        with TemporaryDirectory() as directory, closing(sqlite3.connect(Path(directory) / "wal.sqlite")) as database:
            self.assertEqual(database.execute("PRAGMA journal_mode = WAL").fetchone(), ("wal",))
            database.executescript("""
                CREATE TABLE parent (id INTEGER PRIMARY KEY);
                CREATE TABLE child (parent_id INTEGER REFERENCES parent (id));
                INSERT INTO parent VALUES (1);
                INSERT INTO child VALUES (1);
            """)
            wal = database.serialize()
            self.assertEqual(wal[18:20], b"\x02\x02")
            database.execute("INSERT INTO child VALUES (2)")
            wal_orphan = database.serialize()

        staged, observed = staged_files(wal, wal)
        self.assertTrue(verify_staged_sqlite(staged, **observed))
        self.assertEqual(observed["files"]["ledger.sqlite"], wal)
        for image in (wal_orphan, wal[:18] + b"\x02\x01" + wal[20:]):
            staged, observed = staged_files(wal, image)
            self.assertFalse(verify_staged_sqlite(staged, **observed))

    def test_scoped_cross_store_links_check_current_and_last_promotion(self):
        schema = Path(__file__).resolve().parents[1] / "persistence/sqlite/src"
        tenant, project = self.destination.scope
        ledger_id = "a" * 32
        with closing(sqlite3.connect(":memory:")) as ledger, closing(sqlite3.connect(":memory:")) as snapshots:
            for name in ("schema", "schema_v4", "schema_v5", "schema_v6"):
                ledger.executescript((schema / (name + ".sql")).read_text())
            snapshots.executescript((schema / "snapshots.sql").read_text())
            for db in (ledger, snapshots):
                db.execute("INSERT INTO meta VALUES ('ledger_id', ?)", (ledger_id,))
            ledger.execute("""INSERT INTO workflows VALUES
                (?,?,'wf','task','state',2,'current','digest-2','receipt','record','prior','digest-1','a','b')""",
                (tenant, project))
            snapshots.executemany("INSERT INTO snapshots VALUES (?,?,?,?,1,1)", [
                (tenant, project, "current", "digest-2"), (tenant, "other", "prior", "digest-1")])

            def verify(expected_id=ledger_id):
                files = FILES | {"ledger.sqlite": ledger.serialize(), "snapshots.sqlite": snapshots.serialize()}
                raw = inventory(self.identity, files)
                preview = preview_restore(raw, files, expected_identity=self.identity,
                                          expected_manifest_sha256=sha256(raw), destination=self.destination)
                stage = stage_restore(preview, preview.binding, raw, files)
                return verify_staged_sqlite(stage, observed_destination=self.destination,
                                            raw=raw, files=files, ledger_id=expected_id)

            self.assertFalse(verify())
            snapshots.execute("INSERT INTO snapshots VALUES (?,?, 'prior', 'digest-1',1,1)", (tenant, project))
            self.assertTrue(verify())
            self.assertFalse(verify("b" * 32))
            ledger.execute("UPDATE workflows SET artifact_digest='different'")
            self.assertFalse(verify())
            ledger.execute("UPDATE workflows SET artifact_digest='digest-2'")
            snapshots.execute("UPDATE meta SET value=? WHERE key='ledger_id'", ("b" * 32,))
            self.assertFalse(verify())

    def test_recovery_checks_independent_inventory_at_every_phase(self):
        preview = self.preview()
        staged = stage_restore(preview, preview.binding, self.raw, FILES)
        ready = review_restore(staged, VerificationReport(staged.binding, True, True))
        self.assertEqual(restore_recovery(preview, observed_binding=None, staged_present=False),
                         ("restart-preview",))
        self.assertEqual(restore_recovery(staged, observed_binding=staged.binding, staged_present=True),
                         ("preserve-staged-backup", "verify-store-consistency", "verify-audit-continuity"))
        self.assertEqual(restore_recovery(ready, observed_binding=staged.binding, staged_present=True),
                         ("preserve-staged-backup", "request-operator-review"))
        for phase, binding, presence in ((staged, None, False), (preview, preview.binding, True),
                                         (ready, "different", True), (preview, "different", False)):
            with self.subTest(phase=phase.phase):
                self.assertEqual(restore_recovery(phase, observed_binding=binding, staged_present=presence),
                                 ("reconcile-staging-inventory",))

    def test_recovery_reverifies_destination_and_readback_bytes_after_review(self):
        preview = self.preview()
        staged = stage_restore(preview, preview.binding, self.raw, FILES)
        ready = review_restore(staged, VerificationReport(staged.binding, True, True))
        self.assertEqual(restore_recovery_from_readback(
            ready, observed_destination=self.destination, staged_backup=(self.raw, FILES),
        ), ("preserve-staged-backup", "request-operator-review"))
        for destination, backup in (
            (self.destination, None),
            (self.destination, (self.raw, FILES | {"audit.jsonl": b"changed"})),
            (self.destination, (self.raw + b" ", FILES)),
            (self.destination, (self.raw,)),
            (self.destination, (self.raw, None)),
            (self.destination, (self.raw, tuple(FILES))),
            (replace(self.destination, restore_target="other"), (self.raw, FILES)),
        ):
            with self.subTest(destination=destination, backup=backup is not None):
                self.assertEqual(restore_recovery_from_readback(
                    ready, observed_destination=destination, staged_backup=backup,
                ), ("reconcile-staging-inventory",))
