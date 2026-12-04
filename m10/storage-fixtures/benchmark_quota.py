"""Offline workload driver for the in-memory enterprise quota fixture."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import json
import platform
import resource
from time import perf_counter_ns

from quota_model import (
    CONTRACT, commit_dispatch, new_ledger, read_ownership_receipt, read_receipt,
    recover_ownership, recover_pending, reserve_with_quota,
)
from transaction_model import Attempt, Commit, EffectObservation, Outcome, Phase, Scope


WORKLOAD = "quota-takeover-readback/1"
REPLAY_WORKLOAD = "quota-takeover-readback/2"


def snapshot_digest(ledger, workload=WORKLOAD):
    snapshot = json.dumps(
        {"workload": workload, "ledger": asdict(ledger)},
        default=lambda phase: phase.name, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(snapshot.encode("ascii")).hexdigest()


def percentiles(samples):
    events = sorted(samples)
    return {
        "samples": len(events),
        **{f"p{percentile}_ns": events[(len(events) * percentile + 99) // 100 - 1]
           for percentile in (50, 95, 99)},
    }


def run_workload(tenant_count, workload=WORKLOAD):
    """Exercise quota pressure, lost commit replies and epoch turnover for each tenant."""
    if type(tenant_count) is not int or not 1 <= tenant_count <= 256:
        raise ValueError("tenant count must be in 1..256")
    if workload not in (WORKLOAD, REPLAY_WORKLOAD):
        raise ValueError("unknown quota workload")
    setup_start = perf_counter_ns()
    scopes = tuple(Scope(f"tenant-{index:03}", "project") for index in range(tenant_count))
    ledger = new_ledger(
        {scope.tenant: 1 for scope in scopes},
        {(scope.tenant, label): scope for scope in scopes for label in ("first", "second")},
    )
    setup_ns = perf_counter_ns() - setup_start
    input_digest = snapshot_digest(ledger, workload)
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
    charges = dict.fromkeys((scope.tenant for scope in scopes), 0)
    for index, scope in enumerate(scopes):
        epoch = ledger.epoch
        if workload == REPLAY_WORKLOAD:
            before = ledger
            ledger = checked(reserve_with_quota, Outcome.COMMIT_UNKNOWN, ledger, epoch, scope,
                             "first", "one", "digest", commit=Commit.LOST_BEFORE_COMMIT)
            absent = checked(read_receipt, Outcome.RECEIPT_ABSENT, ledger, epoch, scope, "first", "one", "digest")
            if absent is not None or ledger != before:
                raise RuntimeError("rolled-back reservation changed the ledger")
            ledger = checked(reserve_with_quota, Outcome.COMMIT_UNKNOWN, ledger, epoch, scope,
                             "first", "one", "digest", commit=Commit.LOST_AFTER_COMMIT)
            before = ledger
            reserved = checked(read_receipt, Outcome.RECEIPT_FOUND, ledger, epoch, scope, "first", "one", "digest")
            if reserved != Attempt(scope, "one", "digest"):
                raise RuntimeError("committed reservation receipt differs from the exact request")
            ledger = checked(reserve_with_quota, Outcome.RESUMED, ledger, epoch, scope, "first", "one", "digest")
            if ledger != before:
                raise RuntimeError("reservation replay changed the ledger")
        else:
            ledger = checked(reserve_with_quota, Outcome.RESERVED, ledger, epoch, scope, "first", "one", "digest")
        charges[scope.tenant] = 1
        ledger = checked(reserve_with_quota, Outcome.QUOTA_EXHAUSTED, ledger, epoch, scope, "second", "two", "digest")
        attempt = checked(read_receipt, Outcome.RECEIPT_FOUND, ledger, epoch, scope, "first", "one", "digest")
        ledger = checked(commit_dispatch, Outcome.COMMIT_UNKNOWN, ledger, epoch, scope, "first", attempt,
                         commit=Commit.LOST_AFTER_COMMIT)
        takeover_id = f"takeover-{index}"
        ledger = checked(recover_ownership, Outcome.COMMIT_UNKNOWN, ledger, epoch, charges,
                         takeover_id=takeover_id, commit=Commit.LOST_AFTER_COMMIT)
        receipt = checked(read_ownership_receipt, Outcome.RECEIPT_FOUND, ledger, epoch + 1, takeover_id, epoch)
        if receipt.committed_epoch != epoch + 1 or dict(receipt.charges) != charges:
            raise RuntimeError("ownership receipt differs from the expected quota snapshot")
        ledger = checked(recover_pending, Outcome.FENCED, ledger, epoch, scope, "first")
        ledger = checked(recover_pending, Outcome.UNKNOWN_RECONCILE, ledger, ledger.epoch, scope, "first")
        attempt = checked(read_receipt, Outcome.RECEIPT_FOUND, ledger, ledger.epoch, scope, "first", "one", "digest")
        permit = index + 1
        if attempt != Attempt(scope, "one", "digest", Phase.UNKNOWN_RECONCILE, permit):
            raise RuntimeError("recovered receipt differs from the expected pending permit")
        observation = EffectObservation(scope, "one", "digest", permit)
        ledger = checked(recover_pending, Outcome.CONFIRMED, ledger, ledger.epoch, scope, "first", observation)
        ledger = checked(reserve_with_quota, Outcome.RESERVED, ledger, ledger.epoch, scope, "second", "two", "digest")
    elapsed_ns = perf_counter_ns() - start
    if (ledger.epoch != tenant_count + 1 or ledger.next_permit != tenant_count + 1
            or len(ledger.ownership_receipts) != tenant_count
            or {tenant.name: tenant.in_flight for tenant in ledger.tenants} != charges):
        raise RuntimeError("final transition state differs from the expected epoch, permit and quota snapshot")
    for permit, (scope, tenant) in enumerate(zip(scopes, ledger.tenants, strict=True), start=1):
        observed = [(slot.label, slot.state.grant_scope, slot.state.attempt) for slot in tenant.grants]
        expected = [
            ("first", scope, Attempt(scope, "one", "digest", Phase.CONFIRMED, permit)),
            ("second", scope, Attempt(scope, "two", "digest")),
        ]
        if tenant.name != scope.tenant or tenant.limit != 1 or observed != expected:
            raise RuntimeError("final grant use or receipt differs from the expected tenant snapshot")
    final_digest = snapshot_digest(ledger, workload)
    peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_bytes = peak_rss if platform.system() == "Darwin" else peak_rss * 1024
    latency = {
        f"{operation}/{outcome}": percentiles(samples)
        for (operation, outcome), samples in timings.items()
    }
    return {
        "contract": CONTRACT,
        "profile": "python-in-memory-serial",
        "workload": workload,
        "python": platform.python_version(),
        "tenant_count": tenant_count,
        "grants_per_tenant": 2,
        "in_flight_limit_per_tenant": 1,
        "input_sha256": input_digest,
        "final_snapshot_sha256": final_digest,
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
    parser.add_argument("--workload", choices=(WORKLOAD, REPLAY_WORKLOAD), default=WORKLOAD)
    args = parser.parse_args()
    print(json.dumps(run_workload(args.tenants, args.workload), sort_keys=True))
