from dataclasses import replace
import json
from unittest import TestCase

from backup_fixture import BackupIdentity, MEMBERS, inventory, plan_restore, sha256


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
