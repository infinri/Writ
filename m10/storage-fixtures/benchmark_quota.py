"""Offline workload driver for the in-memory enterprise quota fixture."""

import argparse
from collections import Counter, defaultdict
import json
import platform
import resource
from time import perf_counter_ns

from quota_model import CONTRACT, commit_dispatch, new_ledger, recover_pending, reserve_with_quota
from transaction_model import Commit, EffectObservation, Outcome, Scope


def percentiles(samples):
    events = sorted(samples)
    return {
        "samples": len(events),
        **{f"p{percentile}_ns": events[(len(events) * percentile + 99) // 100 - 1]
           for percentile in (50, 95, 99)},
    }


def run_workload(tenant_count):
    """Exercise quota pressure, lost commit replies and epoch turnover for each tenant."""
    if type(tenant_count) is not int or not 1 <= tenant_count <= 256:
        raise ValueError("tenant count must be in 1..256")
    setup_start = perf_counter_ns()
    scopes = tuple(Scope(f"tenant-{index:03}", "project") for index in range(tenant_count))
    ledger = new_ledger(
        {scope.tenant: 1 for scope in scopes},
        {(scope.tenant, label): scope for scope in scopes for label in ("first", "second")},
    )
    setup_ns = perf_counter_ns() - setup_start
    results = Counter()
    timings = defaultdict(list)

    def checked(operation, expected, *args, **kwargs):
        start = perf_counter_ns()
        updated, outcome = operation(*args, **kwargs)
        timings[(operation.__name__, outcome.name)].append(perf_counter_ns() - start)
        if outcome is not expected:
            raise RuntimeError(f"expected {expected.name}, got {outcome.name}")
        results[outcome.name] += 1
        return updated

    start = perf_counter_ns()
    for index, scope in enumerate(scopes):
        epoch = ledger.epoch
        ledger = checked(reserve_with_quota, Outcome.RESERVED, ledger, epoch, scope, "first", "one", "digest")
        ledger = checked(reserve_with_quota, Outcome.QUOTA_EXHAUSTED, ledger, epoch, scope, "second", "two", "digest")
        attempt = ledger.tenants[index].grants[0].state.attempt
        ledger = checked(commit_dispatch, Outcome.COMMIT_UNKNOWN, ledger, epoch, scope, "first", attempt,
                         commit=Commit.LOST_AFTER_COMMIT)
        ledger = ledger.next_epoch()
        ledger = checked(recover_pending, Outcome.FENCED, ledger, epoch, scope, "first")
        ledger = checked(recover_pending, Outcome.UNKNOWN_RECONCILE, ledger, ledger.epoch, scope, "first")
        permit = ledger.tenants[index].grants[0].state.attempt.permit
        observation = EffectObservation(scope, "one", "digest", permit)
        ledger = checked(recover_pending, Outcome.CONFIRMED, ledger, ledger.epoch, scope, "first", observation)
        ledger = checked(reserve_with_quota, Outcome.RESERVED, ledger, ledger.epoch, scope, "second", "two", "digest")
    elapsed_ns = perf_counter_ns() - start
    peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_bytes = peak_rss if platform.system() == "Darwin" else peak_rss * 1024
    latency = {
        f"{operation}/{outcome}": percentiles(samples)
        for (operation, outcome), samples in timings.items()
    }
    return {
        "contract": CONTRACT,
        "profile": "python-in-memory-serial",
        "python": platform.python_version(),
        "tenant_count": tenant_count,
        "grants_per_tenant": 2,
        "in_flight_limit_per_tenant": 1,
        "transitions": sum(results.values()),
        "outcomes": dict(results),
        "setup_ns": setup_ns,
        "elapsed_ns": elapsed_ns,
        "peak_process_rss_bytes": peak_rss_bytes,
        "latency_by_operation_and_outcome": latency,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenants", type=int, choices=range(1, 257), metavar="1..256", default=64)
    args = parser.parse_args()
    print(json.dumps(run_workload(args.tenants), sort_keys=True))
