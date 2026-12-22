from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from backup_fixture import BackupIdentity, SnapshotSources, inventory, sha256
from durable_backup import (
    BackupConflict, BackupPublicationUncertain, capture_durable_backup, publish_backup, recover_backup, verify_backup,
)
from restore_workflow import Destination, preview_restore


class DurableBackupTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.directory = Path(root.name)
        self.path = self.directory / "backup.zip"
        self.identity = BackupIdentity("tenant", "project", "a" * 40, 1, 2)
        self.files = {"audit.jsonl": b"audit", "ledger.sqlite": b"ledger", "snapshots.sqlite": b"snapshots"}
        self.manifest = inventory(self.identity, self.files)

    def publish(self, path=None, *, max_payload_bytes=4096):
        return publish_backup(
            path or self.path, self.manifest, self.files, expected_identity=self.identity,
            expected_manifest_sha256=sha256(self.manifest), max_payload_bytes=max_payload_bytes,
        )

    def recover(self, *, identity=None, max_payload_bytes=4096):
        return recover_backup(
            self.path, expected_identity=identity or self.identity,
            expected_manifest_sha256=sha256(self.manifest), target_schema_epoch=2,
            max_payload_bytes=max_payload_bytes,
        )

    def test_published_archive_is_private_repeatable_and_readable_by_restore_preview(self):
        self.assertIsNone(self.recover())
        receipt = self.publish()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        previous_inode = self.path.stat().st_ino
        self.assertEqual(self.publish(), receipt)
        self.assertEqual(self.path.stat().st_ino, previous_inode)

        second = self.directory / "second.zip"
        self.publish(second)
        self.assertEqual(second.read_bytes(), self.path.read_bytes())

        restored = self.recover()
        self.assertEqual((restored.plan, restored.manifest, restored.files),
                         (receipt, self.manifest, self.files))
        progress = preview_restore(
            restored.manifest, restored.files, expected_identity=self.identity,
            expected_manifest_sha256=receipt.manifest_sha256,
            destination=Destination(("tenant", "project"), "target", 2),
        )
        self.assertEqual(progress.backup, receipt)

    def test_concurrent_exact_publication_returns_the_same_receipt(self):
        start = Barrier(2)

        def publish():
            start.wait()
            return self.publish()

        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = [workers.submit(publish) for _ in range(2)]
            self.assertEqual(first.result(), second.result())
        self.assertEqual(list(self.directory.iterdir()), [self.path])
        self.assertIsNotNone(self.recover())

    def test_status_verifies_streamed_content_even_with_valid_archive_checksums(self):
        self.files["ledger.sqlite"] = b"a" * (1024 * 1024)
        self.manifest = inventory(self.identity, self.files)
        budget = 2 * 1024 * 1024
        expected = self.publish(max_payload_bytes=budget)

        def check():
            return verify_backup(
                self.path, expected_identity=self.identity, expected_manifest_sha256=sha256(self.manifest),
                target_schema_epoch=2, max_payload_bytes=budget,
            )

        original_read = ZipFile.read

        def manifest_only(archive, member, *args, **kwargs):
            self.assertEqual(member.filename, "manifest.json")
            return original_read(archive, member, *args, **kwargs)

        with patch.object(ZipFile, "read", manifest_only):
            self.assertEqual(check(), expected)
        with ZipFile(self.path, "w", compression=ZIP_STORED) as archive:
            archive.writestr("manifest.json", self.manifest)
            altered = self.files | {"ledger.sqlite": b"b" + self.files["ledger.sqlite"][1:]}
            for name, value in altered.items():
                archive.writestr(name, value)
        with self.assertRaisesRegex(BackupConflict, "independently retained binding"):
            check()

    def test_replacement_during_directory_sync_invalidates_receipt(self):
        self.publish()
        replacement = self.directory / "replacement.zip"
        replacement.write_bytes(b"unverified")
        sync = os.fsync

        def replace_on_sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                replacement.replace(self.path)
            sync(fd)

        with patch("durable_backup.os.fsync", side_effect=replace_on_sync):
            with self.assertRaisesRegex(BackupConflict, "destination changed"):
                self.recover()
        self.assertEqual(self.path.read_bytes(), b"unverified")

    def test_conflicting_file_is_preserved_and_budget_checked(self):
        with self.assertRaises(BackupConflict):
            self.publish(max_payload_bytes=1)
        self.assertFalse(self.path.exists())
        self.publish()
        with self.assertRaises(BackupConflict):
            self.recover(identity=replace(self.identity, project="elsewhere"))
        with self.assertRaises(BackupConflict):
            self.recover(max_payload_bytes=1)
        self.path.write_bytes(b"foreign file")
        with self.assertRaises(BackupConflict):
            self.publish()
        self.assertEqual(self.path.read_bytes(), b"foreign file")
        self.path.unlink()
        self.path.symlink_to("missing")
        with self.assertRaises(BackupConflict):
            self.publish()
        self.assertTrue(self.path.is_symlink())

    def test_matching_archive_requires_private_permissions_and_effective_owner(self):
        self.publish()
        raw = self.path.read_bytes()
        self.path.chmod(0o644)
        with self.assertRaisesRegex(BackupConflict, "private regular file"):
            self.recover()
        with self.assertRaisesRegex(BackupConflict, "private regular file"):
            self.publish()
        self.assertEqual(self.path.read_bytes(), raw)
        self.path.chmod(0o600)
        with patch("durable_backup.os.geteuid", return_value=self.path.stat().st_uid + 1):
            with self.assertRaisesRegex(BackupConflict, "private regular file"):
                self.recover()
            with self.assertRaisesRegex(BackupConflict, "private regular file"):
                self.publish()
        self.assertEqual(self.recover().files, self.files)

    def test_readback_recovers_after_uncertain_directory_sync(self):
        real_sync = os.fsync

        def interrupt_sync(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError("injected directory sync failure")
            real_sync(descriptor)

        with patch("durable_backup.os.fsync", side_effect=interrupt_sync):
            with self.assertRaises(BackupPublicationUncertain) as uncertain:
                self.publish()
        self.assertTrue(self.path.is_file())
        recovered = self.recover()
        self.assertEqual(recovered.files, self.files)
        self.assertEqual(recovered.plan, uncertain.exception.plan)
        self.assertEqual(recovered.plan, self.publish())

    def test_captured_archive_contains_committed_wal_and_lease_loss_never_publishes(self):
        ledger = self.directory / "ledger.sqlite"
        snapshots = self.directory / "snapshots.sqlite"
        with (closing(sqlite3.connect(ledger)) as first,
              closing(sqlite3.connect(snapshots)) as second):
            for name, database in (("ledger", first), ("snapshots", second)):
                self.assertEqual(database.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
                database.execute("PRAGMA wal_autocheckpoint=0")
                database.execute("CREATE TABLE file_identity(name TEXT)")
                database.execute("INSERT INTO file_identity VALUES (?)", (name,))
                database.commit()

            @contextmanager
            def lease(*, revoked=False):
                yield SnapshotSources(self.identity, ledger, snapshots, b"coordinated audit")
                if revoked:
                    raise RuntimeError("coordinator lease lost")

            with self.assertRaisesRegex(RuntimeError, "coordinator lease lost"):
                capture_durable_backup(self.path, self.identity, lease(revoked=True), max_payload_bytes=65536)
            self.assertFalse(self.path.exists())
            real_sync = os.fsync

            def interrupt_sync(descriptor):
                if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                    raise OSError("injected directory sync failure")
                real_sync(descriptor)

            with patch("durable_backup.os.fsync", side_effect=interrupt_sync):
                with self.assertRaises(BackupPublicationUncertain) as uncertain:
                    capture_durable_backup(self.path, self.identity, lease(), max_payload_bytes=65536)
            receipt = uncertain.exception.plan
            self.assertEqual(receipt.identity, self.identity)

        recovered = recover_backup(
            self.path, expected_identity=self.identity, expected_manifest_sha256=receipt.manifest_sha256,
            target_schema_epoch=2, max_payload_bytes=65536,
        )
        self.assertEqual(recovered.files["audit.jsonl"], b"coordinated audit")
        for name in ("ledger", "snapshots"):
            path = self.directory / f"readback-{name}.sqlite"
            path.write_bytes(recovered.files[f"{name}.sqlite"])
            with closing(sqlite3.connect(path)) as database:
                self.assertEqual(database.execute("SELECT name FROM file_identity").fetchall(), [(name,)])

    def test_payload_limit_is_checked_before_allocating_snapshot_mirrors(self):
        ledger = self.directory / "ledger.sqlite"
        with closing(sqlite3.connect(ledger)) as source:
            source.execute("CREATE TABLE evidence(value BLOB)")
            source.commit()
            logical_size = source.execute("PRAGMA page_count").fetchone()[0] * (
                source.execute("PRAGMA page_size").fetchone()[0]
            )

        @contextmanager
        def lease(audit):
            yield SnapshotSources(self.identity, ledger, self.directory / "unused", audit)

        with patch("backup_fixture.sqlite3.connect", wraps=sqlite3.connect) as connect:
            with self.assertRaisesRegex(ValueError, "audit exceeds"):
                capture_durable_backup(self.path, self.identity, lease(b"audit"), max_payload_bytes=1)
            connect.assert_not_called()
            with self.assertRaisesRegex(ValueError, "SQLite snapshot exceeds"):
                capture_durable_backup(self.path, self.identity, lease(b"audit"), max_payload_bytes=logical_size)
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(connect.call_args.args[0], f"{ledger.as_uri()}?mode=ro")
        self.assertFalse(self.path.exists())
