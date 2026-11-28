"""Conventional tests of the synthetic storage transitions."""

from dataclasses import replace
from itertools import permutations
import unittest

from transaction_model import Commit, Outcome, Phase, Scope, State, dispatch_intent, observe_completion, reserve


class Transactions(unittest.TestCase):
    scope = Scope("tenant-1", "project-1")
    initial = State(1, scope)

    def test_competing_reservations_consume_at_most_once_in_each_serialization(self):
        for requests in permutations((("first", "a"), ("second", "b"))):
            state = self.initial
            outcomes = []
            for key, digest in requests:
                state, result = reserve(state, 1, self.scope, key, digest)
                outcomes.append(result)
            self.assertEqual(outcomes, [Outcome.RESERVED, Outcome.GRANT_EXHAUSTED])
            self.assertEqual(state.attempt.key, requests[0][0])

    def test_resume_binds_scope_key_and_digest(self):
        state, _ = reserve(self.initial, 1, self.scope, "key", "digest")
        self.assertEqual(reserve(state, 1, self.scope, "key", "digest"), (state, Outcome.RESUMED))
        self.assertEqual(reserve(state, 1, self.scope, "key", "other"), (state, Outcome.IDENTITY_CONFLICT))
        for scope in (Scope("tenant-2", "project-1"), Scope("tenant-1", "project-2")):
            self.assertEqual(reserve(state, 1, scope, "key", "digest"), (state, Outcome.OUT_OF_SCOPE))

    def test_stale_worker_cannot_reserve_dispatch_or_finalize(self):
        state, _ = reserve(self.initial, 1, self.scope, "key", "digest")
        current = state.next_epoch()
        self.assertEqual(reserve(current, 1, self.scope, "key", "digest"), (current, Outcome.FENCED))
        self.assertEqual(dispatch_intent(current, 1, state.attempt), (current, Outcome.FENCED))
        started, _ = dispatch_intent(current, 2, state.attempt)
        self.assertEqual(observe_completion(started, 1, started.attempt), (started, Outcome.FENCED))
        self.assertEqual(observe_completion(started, 2, replace(started.attempt, digest="other")),
                         (started, Outcome.STATE_CONFLICT))
        completed, result = observe_completion(started, 2, started.attempt)
        self.assertEqual(result, Outcome.CONFIRMED)
        self.assertEqual(completed.attempt.phase, Phase.CONFIRMED)
        self.assertEqual(observe_completion(completed, 2, started.attempt), (completed, Outcome.STATE_CONFLICT))

    def test_unknown_commit_retains_both_durable_possibilities(self):
        state, _ = reserve(self.initial, 1, self.scope, "key", "digest")
        lost_before, outcome_before = dispatch_intent(state, 1, state.attempt, Commit.LOST_BEFORE_COMMIT)
        lost_after, outcome_after = dispatch_intent(state, 1, state.attempt, Commit.LOST_AFTER_COMMIT)
        self.assertEqual(outcome_before, Outcome.COMMIT_UNKNOWN)
        self.assertEqual(outcome_after, Outcome.COMMIT_UNKNOWN)
        self.assertEqual(lost_before.attempt.phase, Phase.RESERVED)
        self.assertEqual(lost_after.attempt.phase, Phase.DISPATCH_INTENT)
        self.assertEqual(reserve(lost_after, 1, self.scope, "key", "digest"), (lost_after, Outcome.STATE_CONFLICT))
        restarted = lost_after.next_epoch()
        self.assertEqual(dispatch_intent(restarted, 2, state.attempt), (restarted, Outcome.STATE_CONFLICT))
        self.assertEqual(reserve(restarted, 2, self.scope, "new", "digest"), (restarted, Outcome.GRANT_EXHAUSTED))


if __name__ == "__main__":
    unittest.main()
