from contextlib import closing, contextmanager
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from backup_fixture import BackupIdentity, MEMBERS, SnapshotSources, capture_backup, inventory, plan_restore, sha256


class BackupFixtureTest(TestCase):
    def setUp(self):
        self.identity = BackupIdentity("tenant", "project", "a" * 40, 7, 2)
        self.files = {
            "ledger.sqlite": b"immutable synthetic ledger",
            "snapshots.sqlite": b"immutable synthetic snapshots",
            "audit.jsonl": b'{"fixture":"audit"}\n',
        }
        self.raw = inventory(self.identity, self.files)

    def plan(self, *, raw=None, files=None, identity=None, digest=None, epoch=2):
        return plan_restore(self.raw if raw is None else raw, self.files if files is None else files,
                            expected_identity=self.identity if identity is None else identity,
                            expected_manifest_sha256=sha256(self.raw) if digest is None else digest,
                            target_schema_epoch=epoch)

    def test_canonical_inventory_contains_exact_authoritative_members(self):
        reverse = dict(reversed(tuple(self.files.items())))
        self.assertEqual(self.raw, inventory(self.identity, reverse))
        members = json.loads(self.raw)["members"]
        self.assertEqual(tuple(row["name"] for row in members), MEMBERS)
        for row in members:
            self.assertEqual(row["sha256"], sha256(self.files[row["name"]]))
            self.assertEqual(row["size"], len(self.files[row["name"]]))

    def test_verified_plan_restores_authoritative_members_and_rebuilds_derived_state(self):
        plan = self.plan()
        self.assertEqual(plan.identity, self.identity)
        self.assertEqual(plan.manifest_sha256, sha256(self.raw))
        self.assertEqual(set(plan.verify_and_restore), set(self.files))
        self.assertEqual(plan.rebuild, ("catalog-index",))

    def test_shared_summary_distinguishes_integrity_from_pending_restore_checks(self):
        summary = self.plan().summary()
        self.assertEqual(summary, {
            "identity": {
                "tenant": "tenant", "project": "project", "source_revision": "a" * 40,
                "generation": 7, "schema_epoch": 2,
            },
            "manifest_sha256": sha256(self.raw),
            "manifest_integrity": "verified",
            "store_consistency": "requires-restore-drill",
            "audit_continuity": "requires-restore-drill",
            "rebuild": ["catalog-index"],
        })

    def test_corrupt_backup_requires_exact_hash_for_each_member(self):
        for name in self.files:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "stored bytes"):
                self.plan(files=self.files | {name: self.files[name] + b"corrupt"})

    def test_complete_inventory_excludes_surplus_streams(self):
        with self.assertRaisesRegex(ValueError, "exactly the authoritative"):
            self.plan(files={key: value for key, value in self.files.items() if key != MEMBERS[0]})
        for name in ("catalog-index", "../outside", "ledger.sqlite.bak"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "exactly the authoritative"):
                self.plan(files=self.files | {name: b"extra"})

    def test_equal_bytes_cannot_rebind_scope_source_or_generation(self):
        for changes in ({"tenant": "other"}, {"project": "other"}, {"source_revision": "b" * 40},
                        {"generation": 6}, {"schema_epoch": 3}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "expected identity"):
                self.plan(identity=replace(self.identity, **changes))

    def test_manifest_digest_encoding_and_schema_epoch_are_explicit(self):
        with self.assertRaisesRegex(ValueError, "expected digest"):
            self.plan(raw=self.raw + b" ")
        noncanonical = b" " + self.raw
        with self.assertRaisesRegex(ValueError, "expected identity or stored bytes"):
            self.plan(raw=noncanonical, digest=sha256(noncanonical))
        for epoch in (1, 3, True):
            with self.subTest(epoch=epoch), self.assertRaisesRegex(ValueError, "incompatible"):
                self.plan(epoch=epoch)

    def test_coordinated_capture_includes_committed_wal_rows_in_both_images(self):
        with TemporaryDirectory() as directory:
            ledger = Path(directory) / "ledger.db"
            snapshots = Path(directory) / "snapshots.db"
            with closing(sqlite3.connect(ledger)) as first, closing(sqlite3.connect(snapshots)) as second:
                for db, name in ((first, "ledger"), (second, "snapshots")):
                    self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
                    db.execute("PRAGMA wal_autocheckpoint=0")
                    db.execute("CREATE TABLE evidence(value TEXT)")
                    db.execute("INSERT INTO evidence VALUES (?)", (name,))
                    db.commit()

                @contextmanager
                def leased_sources():
                    yield SnapshotSources(self.identity, ledger, snapshots, self.files["audit.jsonl"])

                manifest, captured = capture_backup(self.identity, leased_sources())

            plan_restore(manifest, captured, expected_identity=self.identity,
                         expected_manifest_sha256=sha256(manifest), target_schema_epoch=2)
            for name in ("ledger", "snapshots"):
                standalone = Path(directory) / f"standalone-{name}.db"
                standalone.write_bytes(captured[f"{name}.sqlite"])
                with closing(sqlite3.connect(standalone)) as db:
                    self.assertEqual(db.execute("SELECT value FROM evidence").fetchall(), [(name,)])

            @contextmanager
            def lost_lease():
                yield SnapshotSources(self.identity, ledger, snapshots, self.files["audit.jsonl"])
                raise RuntimeError("coordinator lost the snapshot lease")

            with self.assertRaisesRegex(RuntimeError, "lost the snapshot lease"):
                capture_backup(self.identity, lost_lease())

    def test_capture_rejects_substituted_generation_before_opening_stores(self):
        @contextmanager
        def wrong_generation():
            yield SnapshotSources(replace(self.identity, generation=8),
                                  Path("missing-ledger"), Path("missing-snapshots"), b"")

        with self.assertRaisesRegex(ValueError, "differ from the requested backup"):
            capture_backup(self.identity, wrong_generation())

    def test_capture_refuses_a_busy_store_under_the_lease(self):
        with TemporaryDirectory() as directory:
            ledger = Path(directory) / "ledger.db"
            with closing(sqlite3.connect(ledger)) as writer:
                writer.execute("CREATE TABLE evidence(value TEXT)")
                writer.execute("BEGIN EXCLUSIVE")

                @contextmanager
                def leased_sources():
                    yield SnapshotSources(self.identity, ledger, Path(directory) / "unused.db", b"")

                with self.assertRaisesRegex(ValueError, "snapshot is busy"):
                    capture_backup(self.identity, leased_sources())
