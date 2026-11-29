import json
import unittest

from backup_fixture import BackupIdentity, MEMBERS, inventory, plan_restore, sha256
from backup_retention import plan_retention
from operations_fixture import LocalConfig


SCOPE = ("tenant", "project")
CONFIG = LocalConfig("store", "backups", 2)
FILES = {name: name.encode("ascii") for name in MEMBERS}


def backup(generation, *, scope=SCOPE, revision="a" * 40):
    identity = BackupIdentity(*scope, revision, generation, 1)
    manifest = inventory(identity, FILES)
    return plan_restore(manifest, FILES, expected_identity=identity,
                        expected_manifest_sha256=sha256(manifest), target_schema_epoch=1)


class RetentionTests(unittest.TestCase):
    def test_keeps_latest_generations_and_exact_older_recovery_pin(self):
        first, second, third, fourth = (backup(i) for i in range(1, 5))
        # Give pins a tuple of exact manifest digests, independent of listing order.
        pins = (first.manifest_sha256,)
        plan = plan_retention(CONFIG, (second, first, fourth, third), scope=SCOPE, protected=pins)
        self.assertEqual(plan.keep, tuple(item.manifest_sha256 for item in (fourth, third, first)))
        self.assertEqual(plan.expire, (second.manifest_sha256,))
        self.assertEqual(plan, plan_retention(CONFIG, (first, second, third, fourth),
                                             scope=SCOPE, protected=pins))
        public = json.loads(plan.cli_json())
        self.assertEqual(public, plan.api_payload())
        self.assertEqual((public["retained_count"], public["expiry_candidate_count"]), (3, 1))
        self.assertNotIn(first.manifest_sha256, plan.cli_json())
        self.assertNotIn(SCOPE[0], plan.cli_json())

    def test_inventory_changes_bind_a_different_plan(self):
        first, second, third = (backup(i) for i in range(1, 4))
        baseline = plan_retention(CONFIG, (first, second), scope=SCOPE)
        changed_inventory = plan_retention(CONFIG, (first, second, third), scope=SCOPE)
        changed_pin = plan_retention(CONFIG, (first, second), scope=SCOPE, protected=(first.manifest_sha256,))
        self.assertNotEqual(baseline.inventory_sha256, changed_inventory.inventory_sha256)
        self.assertNotEqual(baseline.inventory_sha256, changed_pin.inventory_sha256)

    def test_refuses_ambiguous_inventory_cross_scope_and_missing_recovery_pin(self):
        item = backup(1)
        with self.assertRaisesRegex(ValueError, "ambiguous backup inventory"):
            plan_retention(CONFIG, (item, backup(1, revision="b" * 40)), scope=SCOPE)
        with self.assertRaisesRegex(ValueError, "scope differs"):
            plan_retention(CONFIG, (item, backup(2, scope=("tenant", "other"))), scope=SCOPE)
        with self.assertRaisesRegex(ValueError, "recovery pin differs"):
            plan_retention(CONFIG, (item,), scope=SCOPE, protected=(backup(2).manifest_sha256,))

    def test_empty_inventory_has_no_candidates(self):
        plan = plan_retention(CONFIG, (), scope=SCOPE)
        self.assertEqual(plan.keep, ())
        self.assertEqual(plan.expire, ())
