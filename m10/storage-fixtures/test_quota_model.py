"""Synthetic serializations and lost-reply recovery with exact scoped quotas."""

from dataclasses import replace
from itertools import permutations
import unittest

from quota_model import (
    commit_dispatch, new_ledger, read_ownership_receipt, read_receipt, recover_ownership,
    recover_pending, reserve_with_quota,
)
from transaction_model import Commit, EffectObservation, Outcome, Phase, Scope


ALPHA = Scope("acme", "alpha")
BETA = Scope("acme", "beta")
OTHER = Scope("other", "alpha")


def initial_ledger():
    return new_ledger({"acme": 1, "other": 1}, {
        ("acme", "a"): ALPHA, ("acme", "b"): BETA, ("other", "a"): OTHER,
    })


class QuotaTests(unittest.TestCase):
    def test_each_order_serializes_capacity_across_projects_without_charging_other_tenants(self):
        for requests in permutations(((ALPHA, "a"), (BETA, "b"))):
            ledger = initial_ledger()
            for (scope, label), expected in zip(requests, (Outcome.RESERVED, Outcome.QUOTA_EXHAUSTED)):
                ledger, outcome = reserve_with_quota(ledger, 1, scope, label, label, "digest")
                self.assertIs(outcome, expected)
            ledger, outcome = reserve_with_quota(ledger, 1, OTHER, "a", "a", "digest")
            self.assertIs(outcome, Outcome.RESERVED)
            self.assertEqual(tuple(tenant.in_flight for tenant in ledger.tenants), (1, 1))

    def test_resume_does_not_consume_capacity_twice_and_tenant_key_cannot_change_grant(self):
        ledger, _ = reserve_with_quota(initial_ledger(), 1, ALPHA, "a", "key", "digest")
        self.assertEqual(reserve_with_quota(ledger, 1, ALPHA, "a", "key", "digest"), (ledger, Outcome.RESUMED))
        self.assertEqual(reserve_with_quota(ledger, 1, BETA, "b", "key", "digest"),
                         (ledger, Outcome.IDENTITY_CONFLICT))
        self.assertEqual(reserve_with_quota(ledger, 1, BETA, "a", "key", "digest"),
                         (ledger, Outcome.OUT_OF_SCOPE))
        self.assertEqual(reserve_with_quota(ledger, True, ALPHA, "a", "key", "digest"), (ledger, Outcome.FENCED))

    def test_invalid_receipt_identity_never_consumes_grant_or_quota(self):
        initial = initial_ledger()
        for key, digest in (("", "digest"), ("key", ""), (True, "digest"), ("key", None)):
            with self.subTest(key=key, digest=digest):
                durable, outcome = reserve_with_quota(
                    initial, 1, ALPHA, "a", key, digest, commit=Commit.LOST_AFTER_COMMIT,
                )
                self.assertEqual(durable, initial)
                self.assertIs(outcome, Outcome.INVALID_RECEIPT)
                self.assertEqual(read_receipt(initial, 1, ALPHA, "a", key, digest),
                                 (None, Outcome.INVALID_RECEIPT))
                self.assertEqual(read_receipt(initial, 2, ALPHA, "a", key, digest),
                                 (None, Outcome.FENCED))
        successor, outcome = recover_ownership(initial, 1, {"acme": 0, "other": 0})
        self.assertIs(outcome, Outcome.OWNERSHIP_RECOVERED)
        self.assertIs(reserve_with_quota(successor, 2, ALPHA, "a", "key", "digest")[1],
                      Outcome.RESERVED)

    def test_lost_reservation_reply_and_retry_account_only_the_durable_branch(self):
        initial = initial_ledger()
        for commit, usage, retry in (
            (Commit.LOST_BEFORE_COMMIT, 0, Outcome.RESERVED),
            (Commit.LOST_AFTER_COMMIT, 1, Outcome.RESUMED),
        ):
            ledger, outcome = reserve_with_quota(initial, 1, ALPHA, "a", "key", "digest", commit=commit)
            self.assertIs(outcome, Outcome.COMMIT_UNKNOWN)
            self.assertEqual(ledger.tenants[0].in_flight, usage)
            ledger, outcome = reserve_with_quota(ledger, 1, ALPHA, "a", "key", "digest")
            self.assertIs(outcome, retry)
            self.assertEqual(ledger.tenants[0].in_flight, 1)

    def test_lost_reservation_discovery_distinguishes_foreign_grant_from_absence(self):
        for commit, other_project in (
            (Commit.LOST_BEFORE_COMMIT, Outcome.RECEIPT_ABSENT),
            (Commit.LOST_AFTER_COMMIT, Outcome.IDENTITY_CONFLICT),
        ):
            with self.subTest(commit=commit):
                ledger, outcome = reserve_with_quota(initial_ledger(), 1, ALPHA, "a", "key", "digest", commit=commit)
                self.assertIs(outcome, Outcome.COMMIT_UNKNOWN)
                ledger = ledger.next_epoch()
                self.assertEqual(read_receipt(ledger, 1, BETA, "b", "key", "digest"),
                                 (None, Outcome.FENCED))
                self.assertEqual(read_receipt(ledger, 2, BETA, "b", "key", "digest"),
                                 (None, other_project))
                self.assertEqual(read_receipt(ledger, 2, OTHER, "a", "key", "digest"),
                                 (None, Outcome.RECEIPT_ABSENT))

    def test_unknown_dispatch_and_stale_worker_cannot_release_quota(self):
        ledger, _ = reserve_with_quota(initial_ledger(), 1, ALPHA, "a", "key", "digest")
        reservation = ledger.tenants[0].grants[0].state.attempt
        before, outcome = commit_dispatch(ledger, 1, ALPHA, "a", reservation, commit=Commit.LOST_BEFORE_COMMIT)
        self.assertEqual((before, outcome), (ledger, Outcome.COMMIT_UNKNOWN))
        ledger, outcome = commit_dispatch(ledger, 1, ALPHA, "a", reservation, commit=Commit.LOST_AFTER_COMMIT)
        self.assertIs(outcome, Outcome.COMMIT_UNKNOWN)
        self.assertEqual(ledger.next_permit, 2)
        ledger = ledger.next_epoch()

        self.assertEqual(recover_pending(ledger, 1, ALPHA, "a"), (ledger, Outcome.FENCED))
        ledger, outcome = recover_pending(ledger, 2, ALPHA, "a")
        self.assertIs(outcome, Outcome.UNKNOWN_RECONCILE)
        self.assertIs(ledger.tenants[0].grants[0].state.attempt.phase, Phase.UNKNOWN_RECONCILE)
        self.assertEqual(recover_pending(ledger, 2, ALPHA, "a"), (ledger, Outcome.UNKNOWN_RECONCILE))
        self.assertEqual(commit_dispatch(ledger, 2, ALPHA, "a", reservation), (ledger, Outcome.STATE_CONFLICT))
        self.assertEqual(reserve_with_quota(ledger, 2, BETA, "b", "other", "digest"),
                         (ledger, Outcome.QUOTA_EXHAUSTED))
        observation = EffectObservation(ALPHA, "key", "digest", 1)
        for stale in (replace(observation, scope=BETA), replace(observation, key="other"),
                      replace(observation, digest="changed"), replace(observation, permit=True),
                      replace(observation, permit=2)):
            self.assertEqual(recover_pending(ledger, 2, ALPHA, "a", stale), (ledger, Outcome.STATE_CONFLICT))

        ledger, outcome = recover_pending(ledger, 2, ALPHA, "a", observation)
        self.assertIs(outcome, Outcome.CONFIRMED)
        self.assertEqual(ledger.tenants[0].in_flight, 0)
        self.assertEqual(recover_pending(ledger, 2, ALPHA, "a", observation), (ledger, Outcome.STATE_CONFLICT))
        self.assertEqual(reserve_with_quota(ledger, 2, ALPHA, "a", "different", "digest"),
                         (ledger, Outcome.GRANT_EXHAUSTED))
        ledger, outcome = reserve_with_quota(ledger, 2, BETA, "b", "other", "digest")
        self.assertIs(outcome, Outcome.RESERVED)
        reservation = ledger.tenants[0].grants[1].state.attempt
        ledger, outcome = commit_dispatch(ledger, 2, BETA, "b", reservation)
        self.assertIs(outcome, Outcome.DISPATCH_INTENT)
        self.assertEqual(ledger.tenants[0].grants[1].state.attempt.permit, 2)

    def test_lost_observer_commit_requires_exact_state_discovery_under_current_fence(self):
        start = initial_ledger()
        self.assertEqual(read_receipt(start, 1, ALPHA, "a", "key", "digest"),
                         (None, Outcome.RECEIPT_ABSENT))
        ledger, _ = reserve_with_quota(start, 1, ALPHA, "a", "key", "digest")
        reservation, found = read_receipt(ledger, 1, ALPHA, "a", "key", "digest")
        self.assertIs(found, Outcome.RECEIPT_FOUND)
        ledger, _ = commit_dispatch(ledger, 1, ALPHA, "a", reservation)
        observation = EffectObservation(ALPHA, "key", "digest", 1)

        for commit, usage, phase in (
            (Commit.LOST_BEFORE_COMMIT, 1, Phase.DISPATCH_INTENT),
            (Commit.LOST_AFTER_COMMIT, 0, Phase.CONFIRMED),
        ):
            durable, outcome = recover_pending(ledger, 1, ALPHA, "a", observation, commit=commit)
            self.assertIs(outcome, Outcome.COMMIT_UNKNOWN)
            self.assertEqual(durable.tenants[0].in_flight, usage)
            durable = durable.next_epoch()
            self.assertEqual(read_receipt(durable, 1, ALPHA, "a", "key", "digest"),
                             (None, Outcome.FENCED))
            self.assertEqual(read_receipt(durable, 2, ALPHA, "a", "key", "other"),
                             (None, Outcome.IDENTITY_CONFLICT))
            self.assertEqual(read_receipt(durable, 2, OTHER, "a", "key", "digest"),
                             (None, Outcome.RECEIPT_ABSENT))
            attempt, outcome = read_receipt(durable, 2, ALPHA, "a", "key", "digest")
            self.assertIs(outcome, Outcome.RECEIPT_FOUND)
            self.assertIs(attempt.phase, phase)
            # Even the branch that still holds a charge has already committed dispatch.
            self.assertEqual(commit_dispatch(durable, 2, ALPHA, "a", reservation),
                             (durable, Outcome.STATE_CONFLICT))

    def test_takeover_lost_reply_distinguishes_exact_commit_from_competing_takeover(self):
        initial, _ = reserve_with_quota(initial_ledger(), 1, ALPHA, "a", "key", "digest")
        charges = {"acme": 1, "other": 0}
        before, outcome = recover_ownership(initial, 1, charges, takeover_id="takeover-a",
                                            commit=Commit.LOST_BEFORE_COMMIT)
        self.assertEqual((before, outcome), (initial, Outcome.COMMIT_UNKNOWN))
        self.assertEqual(read_ownership_receipt(before, 1, "takeover-a", 1),
                         (None, Outcome.RECEIPT_ABSENT))

        after, outcome = recover_ownership(initial, 1, charges, takeover_id="takeover-a",
                                           commit=Commit.LOST_AFTER_COMMIT)
        self.assertIs(outcome, Outcome.COMMIT_UNKNOWN)
        self.assertEqual(read_ownership_receipt(after, 1, "takeover-a", 1), (None, Outcome.FENCED))
        receipt, outcome = read_ownership_receipt(after, 2, "takeover-a", 1)
        self.assertIs(outcome, Outcome.RECEIPT_FOUND)
        self.assertEqual(receipt.committed_epoch, 2)
        self.assertEqual(receipt.charges, (("acme", 1), ("other", 0)))

        competing, outcome = recover_ownership(initial, 1, charges, takeover_id="takeover-b")
        self.assertIs(outcome, Outcome.OWNERSHIP_RECOVERED)
        self.assertEqual(competing.epoch, after.epoch)
        self.assertEqual(read_ownership_receipt(competing, 2, "takeover-a", 1),
                         (None, Outcome.RECEIPT_ABSENT))
        self.assertEqual(recover_ownership(after, 2, charges, takeover_id="takeover-a"),
                         (after, Outcome.IDENTITY_CONFLICT))
        self.assertEqual(read_ownership_receipt(after, 2, "takeover-a", 2),
                         (None, Outcome.IDENTITY_CONFLICT))

        later, outcome = recover_ownership(after, 2, charges, takeover_id="takeover-c")
        self.assertIs(outcome, Outcome.OWNERSHIP_RECOVERED)
        self.assertEqual(read_ownership_receipt(later, 3, "takeover-a", 1),
                         (receipt, Outcome.RECEIPT_FOUND))

    def test_recovery_reconciles_charges_and_fences_previous_epoch(self):
        ledger, _ = reserve_with_quota(initial_ledger(), 1, ALPHA, "a", "a", "digest")
        reserved, _ = read_receipt(ledger, 1, ALPHA, "a", "a", "digest")
        ledger, _ = commit_dispatch(ledger, 1, ALPHA, "a", reserved, commit=Commit.LOST_AFTER_COMMIT)
        ledger, _ = recover_pending(ledger, 1, ALPHA, "a")
        recovered, outcome = recover_ownership(ledger, 1, {"acme": 1, "other": 0})
        self.assertIs(outcome, Outcome.OWNERSHIP_RECOVERED)
        self.assertEqual(recovered.epoch, 2)
        self.assertEqual(recovered.next_permit, ledger.next_permit)
        self.assertEqual(recover_ownership(recovered, 1, {}), (recovered, Outcome.FENCED))
        self.assertEqual(reserve_with_quota(recovered, 2, BETA, "b", "b", "digest"),
                         (recovered, Outcome.QUOTA_EXHAUSTED))
        receipt, outcome = read_receipt(recovered, 2, ALPHA, "a", "a", "digest")
        self.assertIs(outcome, Outcome.RECEIPT_FOUND)
        self.assertIs(receipt.phase, Phase.UNKNOWN_RECONCILE)
        observation = EffectObservation(ALPHA, "a", "digest", receipt.permit)
        completed, outcome = recover_pending(recovered, 2, ALPHA, "a", observation)
        self.assertIs(outcome, Outcome.CONFIRMED)
        finalized, outcome = recover_ownership(completed, 2, {"acme": 0, "other": 0})
        self.assertIs(outcome, Outcome.OWNERSHIP_RECOVERED)
        self.assertIs(reserve_with_quota(finalized, 3, BETA, "b", "b", "digest")[1], Outcome.RESERVED)

    def test_recovery_refuses_count_mismatch_and_reused_permits(self):
        ledger = initial_ledger()
        for scope in (ALPHA, OTHER):
            ledger, _ = reserve_with_quota(ledger, 1, scope, "a", "key", "digest")
            reserved, _ = read_receipt(ledger, 1, scope, "a", "key", "digest")
            ledger, _ = commit_dispatch(ledger, 1, scope, "a", reserved)
        for recorded in ({"acme": 0, "other": 1}, {"acme": True, "other": 1}, {"acme": 1}):
            with self.subTest(recorded=recorded), self.assertRaisesRegex(ValueError, "durable quota charges"):
                recover_ownership(ledger, 1, recorded)
        acme, other = ledger.tenants
        slot, = other.grants
        invalid_state = replace(slot.state, attempt=replace(slot.state.attempt, permit=1))
        invalid = replace(ledger, tenants=(acme, replace(other, grants=(replace(slot, state=invalid_state),))))
        with self.assertRaisesRegex(ValueError, "duplicate receipt permit"):
            recover_ownership(invalid, 1, {"acme": 1, "other": 1})
        with self.assertRaisesRegex(ValueError, "receipt permit"):
            recover_ownership(replace(ledger, next_permit=2), 1, {"acme": 1, "other": 1})
