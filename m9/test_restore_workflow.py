"""Functional offline tests for restore staging and interruption."""

from dataclasses import replace
import unittest

from backup_fixture import inventory, sha256
from restore_workflow import (
    Destination, RestorePhase, VerificationReport, preview_restore, restore_recovery,
    review_restore, stage_restore,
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
