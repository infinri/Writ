"""Check offline restore publication, reconnect and ambiguous replies."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backup_fixture import inventory, sha256
from durable_restore import (
    AuditReview, StagingConflict, read_staged_backup, recover_staged_restore,
    recover_staged_review, review_staged_restore, stage_backup,
)
from restore_workflow import Destination, RestorePhase, preview_restore, restore_recovery_from_readback
from test_install_fixture import FILES, PACKAGE_A, installation


class DurableRestoreTests(unittest.TestCase):
    def setUp(self):
        installed = installation("a", 1, 1, (1,), PACKAGE_A)
        self.manifest = inventory(installed.identity, FILES)
        self.preview = preview_restore(
            self.manifest, FILES, expected_identity=installed.identity,
            expected_manifest_sha256=sha256(self.manifest),
            destination=Destination(installed.scope, "staging-1", 1),
        )
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "staged.sqlite"

    def stage(self):
        return stage_backup(self.path, self.preview, self.manifest, FILES)

    def test_exact_concurrent_stage_and_reconnect(self):
        with ThreadPoolExecutor(max_workers=2) as workers:
            calls = [workers.submit(self.stage) for _ in range(2)]
            first, second = (call.result() for call in calls)
        self.assertIs(first.phase, RestorePhase.STAGED)
        self.assertEqual(first, second)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        readback = read_staged_backup(self.path, first)
        self.assertEqual(readback, (self.manifest, FILES))
        self.assertEqual(restore_recovery_from_readback(
            first, observed_destination=first.destination, staged_backup=readback,
        ), ("preserve-staged-backup", "verify-store-consistency", "verify-audit-continuity"))

    def test_prepublication_failure_allows_retry(self):
        with patch("durable_restore.os.link", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.stage()
        self.assertIsNone(recover_staged_restore(self.path, self.preview))
        self.assertIs(self.stage().phase, RestorePhase.STAGED)

    def test_lost_reply_recovers_without_the_original_streams(self):
        with patch("durable_restore.os.fsync", side_effect=OSError("sync interrupted")):
            with self.assertRaisesRegex(OSError, "sync interrupted"):
                self.stage()
        recovered = recover_staged_restore(self.path, self.preview)
        self.assertIs(recovered.phase, RestorePhase.STAGED)
        self.assertEqual(recovered, self.stage())

    def test_final_sync_detects_staged_name_or_permission_change(self):
        real_sync = os.fsync
        for change in ("replace", "permissions"):
            for operation in (self.stage, lambda: recover_staged_restore(self.path, self.preview)):
                with self.subTest(change=change, operation=operation):
                    self.stage()

                    def alter_stage(fd):
                        if stat.S_ISDIR(os.fstat(fd).st_mode):
                            if change == "replace":
                                self.path.replace(self.path.with_suffix(".old"))
                                self.path.write_bytes(b"unverified replacement")
                            else:
                                self.path.chmod(0o644)
                        real_sync(fd)

                    try:
                        with patch("durable_restore.os.fsync", side_effect=alter_stage):
                            with self.assertRaises(StagingConflict):
                                operation()
                    finally:
                        self.path.unlink()

    def test_stage_command_rechecks_private_directory_before_acknowledgment(self):
        from check_backup import BackupCheck
        from durable_backup import publish_backup
        from stage_restore import stage

        identity = self.preview.backup.identity
        archive = self.path.with_suffix(".zip")
        check = BackupCheck(archive, identity, sha256(self.manifest), 1, 64 * 1024)
        publish_backup(archive, self.manifest, FILES, expected_identity=identity,
                       expected_manifest_sha256=check.manifest_sha256, max_payload_bytes=check.max_payload_bytes)
        stage_dir = self.path.parent / "stage"
        stage_dir.mkdir(mode=0o700)
        real_sync = os.fsync

        def change_directory(fd):
            if os.path.samestat(os.fstat(fd), stage_dir.stat()):
                stage_dir.chmod(0o711)
            real_sync(fd)

        with patch("durable_restore.os.fsync", side_effect=change_directory):
            with self.assertRaisesRegex(ValueError, "private"):
                stage(check, self.preview.destination, stage_dir / self.path.name)

    def test_bound_destination_and_bytes_cannot_be_substituted(self):
        self.stage()
        other = replace(self.preview, destination=replace(self.preview.destination, restore_target="other"))
        with self.assertRaisesRegex(StagingConflict, "reviewed destination"):
            stage_backup(self.path, other, self.manifest, FILES)

        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE member SET body = ? WHERE name = 'audit.jsonl'", (b"changed",))
        with self.assertRaisesRegex(StagingConflict, "reviewed backup bytes"):
            recover_staged_restore(self.path, self.preview)
        with self.assertRaises(StagingConflict):
            self.stage()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT body FROM member WHERE name = 'audit.jsonl'").fetchone(),
                             (b"changed",))

    def test_rejected_oversized_member_is_never_read_into_python(self):
        import durable_restore

        self.stage()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE member SET body = zeroblob(8388608) WHERE name = 'ledger.sqlite'")
        # A query that materializes the oversized row fails SQLite's length
        # limit. A size check on the stored blob can reject it before reading.
        with closing(sqlite3.connect(self.path)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
            with self.assertRaisesRegex(StagingConflict, "reviewed backup bytes"):
                durable_restore._read_staged_backup(db, self.preview)

    def test_symlink_and_different_file_are_preserved_as_conflicts(self):
        target = self.path.with_suffix(".txt")
        target.write_bytes(b"existing content")
        self.path.symlink_to(target)
        with self.assertRaisesRegex(StagingConflict, "regular file"):
            self.stage()
        os.unlink(self.path)
        self.path.write_bytes(b"existing content")
        with self.assertRaises(StagingConflict):
            self.stage()
        self.assertEqual(self.path.read_bytes(), target.read_bytes())


    def review_inputs(self):
        with closing(sqlite3.connect(self.path.with_name("source.sqlite"))) as database:
            self.assertEqual(database.execute("PRAGMA journal_mode = WAL").fetchone(), ("wal",))
            database.execute("CREATE TABLE fixture (id INTEGER PRIMARY KEY)")
            image = database.serialize()
            self.assertEqual(image[18:20], b"\x02\x02")
        files = FILES | {"ledger.sqlite": image, "snapshots.sqlite": image}
        manifest = inventory(self.preview.backup.identity, files)
        preview = preview_restore(
            manifest, files, expected_identity=self.preview.backup.identity,
            expected_manifest_sha256=sha256(manifest), destination=self.preview.destination,
        )
        staged = stage_backup(self.path, preview, manifest, files)
        audit = AuditReview(staged.binding, sha256(b"independently reviewed audit fixture"), True)
        return staged, {"observed_destination": staged.destination, "audit": audit}

    def test_review_readback_requires_exact_retained_evidence_and_staged_bytes(self):
        staged, review = self.review_inputs()
        before = read_staged_backup(self.path, staged)
        self.assertIsNone(recover_staged_review(self.path, staged, **review))
        with ThreadPoolExecutor(max_workers=2) as workers:
            calls = [workers.submit(review_staged_restore, self.path, staged, **review) for _ in range(2)]
            first, second = (call.result() for call in calls)
        self.assertIs(first.phase, RestorePhase.REVIEW_READY)
        self.assertEqual(first, second)
        self.assertEqual(first, recover_staged_review(self.path, staged, **review))
        self.assertEqual(before, read_staged_backup(self.path, staged))

        different = review | {"audit": replace(review["audit"], evidence_sha256="0" * 64)}
        with self.assertRaisesRegex(StagingConflict, "independently retained audit evidence"):
            recover_staged_review(self.path, staged, **different)
        with self.assertRaisesRegex(StagingConflict, "independently retained audit evidence"):
            review_staged_restore(self.path, staged, **different)

        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute("UPDATE member SET body = X'00' WHERE name = 'ledger.sqlite'")
        with self.assertRaisesRegex(StagingConflict, "reviewed backup bytes"):
            recover_staged_review(self.path, staged, **review)

    def test_review_checks_destination_and_real_sqlite_consistency(self):
        staged = self.stage()
        audit = AuditReview(staged.binding, "a" * 64, True)
        with self.assertRaisesRegex(ValueError, "staged destination"):
            review_staged_restore(self.path, staged, audit=audit,
                                  observed_destination=replace(staged.destination, restore_target="other"))
        with self.assertRaisesRegex(ValueError, "independently reviewed"):
            review_staged_restore(self.path, staged, audit=replace(audit, continuous=False),
                                  observed_destination=staged.destination)
        with self.assertRaisesRegex(ValueError, "store consistency"):
            review_staged_restore(self.path, staged, audit=audit, observed_destination=staged.destination)
        self.assertIsNone(recover_staged_review(self.path, staged, audit=audit,
                                                observed_destination=staged.destination))

    def test_interrupted_review_insert_leaves_stage_recoverable_and_allows_retry(self):
        staged, review = self.review_inputs()
        with closing(sqlite3.connect(self.path)) as database:
            database.executescript("""
                CREATE TABLE restore_review (
                    id INTEGER PRIMARY KEY, binding TEXT, audit_evidence_sha256 TEXT
                );
                CREATE TRIGGER interrupt_review BEFORE INSERT ON restore_review
                BEGIN SELECT RAISE(ABORT, 'interrupted review'); END;
            """)
        with self.assertRaisesRegex(StagingConflict, "transaction could not be confirmed"):
            review_staged_restore(self.path, staged, **review)
        self.assertIsNone(recover_staged_review(self.path, staged, **review))
        with closing(sqlite3.connect(self.path)) as database:
            database.execute("DROP TRIGGER interrupt_review")
        ready = review_staged_restore(self.path, staged, **review)
        self.assertEqual(ready, recover_staged_review(self.path, staged, **review))

    def test_recovery_checks_sqlite_even_with_an_exact_review_receipt(self):
        staged = self.stage()
        audit = AuditReview(staged.binding, "a" * 64, True)
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute("CREATE TABLE restore_review ("
                             "id INTEGER PRIMARY KEY, binding TEXT, audit_evidence_sha256 TEXT)")
            database.execute("INSERT INTO restore_review VALUES (1, ?, ?)",
                             (audit.binding, audit.evidence_sha256))
        with self.assertRaisesRegex(ValueError, "store consistency"):
            recover_staged_review(self.path, staged, observed_destination=staged.destination, audit=audit)
