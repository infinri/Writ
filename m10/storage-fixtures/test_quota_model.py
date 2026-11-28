"""Synthetic serializations and lost-reply recovery with exact scoped quotas."""

from dataclasses import replace
from itertools import permutations
import unittest

from quota_model import commit_dispatch, new_ledger, recover_pending, reserve_with_quota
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
