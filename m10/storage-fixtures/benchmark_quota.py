"""Offline workload driver for the in-memory enterprise quota fixture."""

import argparse
from collections import Counter
import json
import platform
from time import perf_counter_ns

from quota_model import CONTRACT, commit_dispatch, new_ledger, recover_pending, reserve_with_quota
from transaction_model import Commit, EffectObservation, Outcome, Scope


def run_workload(tenant_count):
    """Exercise quota pressure, lost commit replies and epoch turnover for each tenant."""
    if type(tenant_count) is not int or not 1 <= tenant_count <= 256:
        raise ValueError("tenant count must be in 1..256")
    scopes = tuple(Scope(f"tenant-{index:03}", "project") for index in range(tenant_count))
    ledger = new_ledger(
        {scope.tenant: 1 for scope in scopes},
        {(scope.tenant, label): scope for scope in scopes for label in ("first", "second")},
    )
    results = Counter()

    def checked(transition, expected):
        updated, outcome = transition
        if outcome is not expected:
            raise RuntimeError(f"expected {expected.name}, got {outcome.name}")
        results[outcome.name] += 1
        return updated

    start = perf_counter_ns()
    for index, scope in enumerate(scopes):
        epoch = ledger.epoch
        ledger = checked(reserve_with_quota(ledger, epoch, scope, "first", "one", "digest"), Outcome.RESERVED)
        ledger = checked(reserve_with_quota(ledger, epoch, scope, "second", "two", "digest"), Outcome.QUOTA_EXHAUSTED)
        attempt = ledger.tenants[index].grants[0].state.attempt
        ledger = checked(commit_dispatch(ledger, epoch, scope, "first", attempt, commit=Commit.LOST_AFTER_COMMIT),
                         Outcome.COMMIT_UNKNOWN)
        ledger = ledger.next_epoch()
        ledger = checked(recover_pending(ledger, epoch, scope, "first"), Outcome.FENCED)
        ledger = checked(recover_pending(ledger, ledger.epoch, scope, "first"), Outcome.UNKNOWN_RECONCILE)
        permit = ledger.tenants[index].grants[0].state.attempt.permit
        observation = EffectObservation(scope, "one", "digest", permit)
        ledger = checked(recover_pending(ledger, ledger.epoch, scope, "first", observation), Outcome.CONFIRMED)
        ledger = checked(reserve_with_quota(ledger, ledger.epoch, scope, "second", "two", "digest"), Outcome.RESERVED)
    return {
        "contract": CONTRACT,
        "profile": "python-in-memory-serial",
        "python": platform.python_version(),
        "tenant_count": tenant_count,
        "grants_per_tenant": 2,
        "in_flight_limit_per_tenant": 1,
        "transitions": sum(results.values()),
        "outcomes": dict(results),
        "elapsed_ns": perf_counter_ns() - start,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenants", type=int, choices=range(1, 257), metavar="1..256", default=64)
    args = parser.parse_args()
    print(json.dumps(run_workload(args.tenants), sort_keys=True))
