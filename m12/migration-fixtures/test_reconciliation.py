import hashlib
import json
import unittest
from dataclasses import replace

from reconciliation import (
    Conflict, ImportReceipt, ProjectedRow, RollbackState, ScopedRelationship, apply_rollback,
    plan_digest, prepare_rollback,
    reconcile_export,
)


class ReconciliationTests(unittest.TestCase):
    def reconcile(self, existing=(), *, relationships=()):
        commit = "a" * 40
        raw = json.dumps({
            "source_commit": commit,
            "records": [
                {"id": key, "kind": kind, "tenant": "t", "project": "p"}
                for key, kind in (("b", "approval"), ("a", "doctrine"))
            ],
            "relationships": list(relationships),
        }).encode()
        return reconcile_export(raw, existing=existing, source_commit=commit,
                                source_digest=hashlib.sha256(raw).hexdigest(),
                                tenant="t", project="p")

    def test_exact_replay_and_rollback_only_cover_new_rows(self):
        first = self.reconcile()
        self.assertEqual([row.key.legacy_id for row in first.additions], ["a", "b"])
        self.assertEqual(first.rollback_removals, first.additions[::-1])
        prior, added = first.additions
        partial = self.reconcile([prior])
        self.assertEqual(partial.unchanged, (prior,))
        self.assertEqual(partial.rollback_removals, (added,))
        replay = self.reconcile(reversed(first.additions))
        self.assertEqual(replay.additions, ())
        self.assertEqual(replay.rollback_removals, ())
        self.assertEqual(replay.unchanged, first.additions)

    def test_conflicts_preserve_both_bindings_and_block_inverse(self):
        expected, _ = self.reconcile().additions
        previous = replace(expected, source_sha256="b" * 64)
        unrelated = replace(previous, key=replace(previous.key, legacy_id="other"))
        report = self.reconcile([unrelated, previous])
        self.assertEqual(report.conflicts, (Conflict(expected, previous),))
        self.assertEqual(report.existing_only, (unrelated,))
        self.assertEqual(report.rollback_removals, ())

    def test_refuses_duplicate_and_cross_scope_input(self):
        record = self.reconcile().additions[0]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.reconcile([record, record])
        with self.assertRaisesRegex(ValueError, "out-of-scope"):
            self.reconcile([replace(record, key=replace(record.key, tenant="other"))])


    def test_relationships_follow_nodes_and_roll_back_before_nodes(self):
        links = [{"type": "SUPPORTS", "source": "a", "target": "b"}]
        first = self.reconcile(relationships=links)
        a, b, edge = first.additions
        self.assertIsInstance(edge.key, ScopedRelationship)
        self.assertEqual(edge.disposition, "review_required")
        self.assertEqual(first.rollback_removals, (edge, b, a))
        replay = self.reconcile((edge, b, a), relationships=links)
        self.assertEqual(replay.unchanged, first.additions)
        self.assertEqual(replay.rollback_removals, ())
        with self.assertRaisesRegex(ValueError, "missing endpoint"):
            self.reconcile((edge, a), relationships=links)

    def test_rollback_requires_receipt_owned_exact_rows_and_preserves_preexisting_data(self):
        links = [{"type": "SUPPORTS", "source": "a", "target": "b"}]
        existing = self.reconcile(relationships=links).additions[0]
        plan = self.reconcile((existing,), relationships=links)
        prior = ProjectedRow(existing, "prior")
        created = tuple(ProjectedRow(row, "committed-import") for row in plan.additions)
        receipt = ImportReceipt("committed-import", plan_digest(plan), plan.additions)

        def prepare(projected, receipt=receipt):
            return prepare_rollback(
                plan, receipt, expected_receipt="committed-import", current=projected,
            )

        self.assertEqual(prepare((prior, *created)), created[::-1])
        with self.assertRaisesRegex(ValueError, "reviewed reconciliation"):
            prepare((prior, *created), replace(receipt, plan_sha256="b" * 64))
        with self.assertRaisesRegex(ValueError, "receipt ownership"):
            prepare((prior, replace(created[0], created_by_receipt="replacement"), created[1]))
        with self.assertRaisesRegex(ValueError, "changed"):
            changed = replace(created[0], lineage=replace(created[0].lineage, source_sha256="b" * 64))
            prepare((prior, changed, created[1]))
        with self.assertRaisesRegex(ValueError, "missing endpoint"):
            incoming = replace(created[1].lineage, key=replace(created[1].lineage.key, kind="RELATED_TO"))
            prepare((prior, *created, ProjectedRow(incoming, "later")))

    def test_atomic_rollback_receipt_replay_leaves_subsequent_rows_untouched(self):
        plan = self.reconcile()
        imported = ImportReceipt("import-one", plan_digest(plan), plan.additions)
        rows = tuple(ProjectedRow(row, imported.receipt_id) for row in plan.additions)
        state = RollbackState("t", "p", rows)
        rolled_back, receipt = apply_rollback(state, plan, imported, expected_receipt=imported.receipt_id)
        self.assertEqual(rolled_back.rows, ())
        self.assertEqual(receipt.removed, plan.rollback_removals)
        self.assertEqual(rolled_back.receipts, (receipt,))

        later = replace(rolled_back, rows=(replace(rows[0], created_by_receipt="import-two"),))
        self.assertEqual(apply_rollback(later, plan, imported, expected_receipt=imported.receipt_id),
                         (later, receipt))
        changed = replace(later, receipts=(replace(receipt, removed=()),))
        with self.assertRaisesRegex(ValueError, "stored rollback receipt"):
            apply_rollback(changed, plan, imported, expected_receipt=imported.receipt_id)
        with self.assertRaisesRegex(ValueError, "duplicate stored receipt"):
            replace(later, receipts=(receipt, receipt))
        with self.assertRaisesRegex(ValueError, "receipt differs in scope"):
            replace(later, project="other")
        with self.assertRaisesRegex(ValueError, "reviewed scope"):
            apply_rollback(replace(state, project="other"), plan, imported, expected_receipt=imported.receipt_id)

    def test_rollback_precondition_failure_cannot_write_a_receipt(self):
        plan = self.reconcile(relationships=[{"type": "SUPPORTS", "source": "a", "target": "b"}])
        imported = ImportReceipt("import-one", plan_digest(plan), plan.additions)
        rows = tuple(ProjectedRow(row, imported.receipt_id) for row in plan.additions)
        surviving_link = replace(plan.additions[-1], key=replace(plan.additions[-1].key, kind="RELATED_TO"))
        state = RollbackState("t", "p", (*rows, ProjectedRow(surviving_link, "unrelated")))
        with self.assertRaisesRegex(ValueError, "missing endpoint"):
            apply_rollback(state, plan, imported, expected_receipt=imported.receipt_id)
        self.assertEqual(state.rows[:3], rows)
        self.assertEqual(state.receipts, ())
