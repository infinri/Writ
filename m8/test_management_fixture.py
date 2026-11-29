from dataclasses import replace
from unittest import TestCase

from management_fixture import RecallManagement
from recall_fixture import RetentionReport
from test_recall_fixture import OTHER_PROJECT, SCOPE, edge, memory


class ManagementFixtureTest(TestCase):
    def test_retention_preview_detects_stale_and_changed_impact(self):
        manager = RecallManagement(SCOPE, "primary")
        alpha = memory("alpha", retained=6)
        manager.reconcile([alpha])
        original = manager.preview_retention(6)
        self.assertEqual(original.report, RetentionReport(1, 0))
        self.assertEqual(manager.get("alpha", 5), alpha)

        beta = memory("beta", retained=6)
        manager.reconcile([beta], [edge("alpha", "beta")])
        with self.assertRaisesRegex(ValueError, "stale"):
            manager.apply_cleanup(original)
        preview = manager.preview_retention(6)
        self.assertEqual(preview.report, RetentionReport(2, 1))
        with self.assertRaisesRegex(ValueError, "impact"):
            manager.apply_cleanup(replace(preview, report=RetentionReport(2, 0)))
        self.assertEqual(manager.get("alpha", 5), alpha)
        receipt = manager.apply_cleanup(preview)
        self.assertIsNone(manager.get("alpha", 5))
        self.assertEqual(manager.apply_cleanup(preview), receipt)
        self.assertEqual(receipt.committed_revision, manager.revision)

    def test_deletion_and_mixed_scope_import_keep_unrelated_state_isolated(self):
        manager = RecallManagement(SCOPE, "primary")
        other = RecallManagement(OTHER_PROJECT, "secondary")
        alpha = memory("alpha")
        outsider = memory("alpha", scope=OTHER_PROJECT)
        with self.assertRaisesRegex(ValueError, "scope"):
            manager.reconcile([alpha, outsider])
        self.assertEqual(manager.revision, 0)
        self.assertIsNone(manager.get("alpha", 5))
        manager.reconcile([alpha])
        other.reconcile([outsider])
        plan = manager.preview_deletion("alpha")
        with self.assertRaisesRegex(ValueError, "scope"):
            other.apply_cleanup(plan)
        same_scope = RecallManagement(SCOPE, "different-store")
        same_scope.reconcile([alpha])
        with self.assertRaisesRegex(ValueError, "store"):
            same_scope.apply_cleanup(plan)
        manager.revoke(alpha.consent.consent_id, 5)
        with self.assertRaisesRegex(ValueError, "stale"):
            manager.apply_cleanup(plan)
        plan = manager.preview_deletion("alpha")
        receipt = manager.apply_cleanup(plan)
        self.assertIsNone(manager.get("alpha", 4))
        self.assertEqual(other.get("alpha", 5), outsider)
        with self.assertRaisesRegex(ValueError, "deleted"):
            manager.reconcile([alpha])
        manager.reconcile([memory("beta")])
        self.assertEqual(manager.apply_cleanup(plan), receipt)
