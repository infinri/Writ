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
    StagingConflict, read_staged_backup, recover_staged_restore, stage_backup,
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
