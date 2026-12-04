# M10 PostgreSQL benchmark preparation

Status is an opt-in test plan. Record the reviewed PostgreSQL and driver
versions and the candidate schema and adapter commits before running it.
The target is a fresh disposable cluster created for this run, with synthetic
ledger rows, dedicated ordinary writer and observer roles, and a local Unix
socket. Use the same database, driver, transaction isolation, durability
settings and schema as the proposed operating profile. Neither the plan nor
the in-memory benchmark starts a server.

## Fixed workloads

Use deterministic tenant and operation keys and retain the seed, exact
input digest and adapter version. Run each workload with 16, 64 and 256
tenants. Each starts with two scoped grants per tenant and one outstanding
slot per tenant. Run one worker first, then test four and sixteen workers
once the multi-worker contract is approved. Use separate processes and
ordinary independent database connections. Keep warmup separate from
measurement and repeat each measured run three times from the same seeded
before-state.

| Workload | Required observations |
| --- | --- |
| Reserve and release | Replay an existing reservation without a second charge. Refuse a distinct reservation while capacity is full. After one terminal observation, reserve the other grant exactly once. |
| Contended tenant | Start two different reservation operations on a barrier. Verify a single winner under one unit of quota. Issue the same operations for other tenants and verify independent capacity. |
| Receipt discovery | Use ordinary transaction completion and client-side omission of a synthetic reply to exercise receipt discovery. Confirm exact fingerprint and grant binding, and record any pending outcome before another request. |
| Worker takeover | Move ownership with a pending synthetic receipt. Verify the previous epoch cannot commit further work. Recover the exact receipt and retain capacity until the independent synthetic observer confirms it. |
| Migration verification | Compare all authoritative stream counts and stable row digests before and after a staged conversion. Include carried in-flight and unknown-reconcile receipts and check quota before admitting the candidate writer. |

Measure elapsed time for index/schema and workload setup separately.
Record throughput and p50, p95 and p99 for each operation and outcome.
Include client and server peak resident memory, data size, lock wait time,
deadlocks, serialization failures, actual retry counts and transaction
timeouts. Record the host, filesystem, CPU limit and PostgreSQL configuration.
Report rejected, timed-out and unresolved operations separately from success.
A run with missing outcomes or a broken accounting invariant fails even if
its latency is low.

## Reproduce the current offline baseline

From the Writ root, use one process per repetition.

```sh
python3 -B -m unittest discover -s m10/storage-fixtures
for tenants in 16 64 256; do
  for repetition in 1 2 3; do
    python3 -B m10/storage-fixtures/benchmark_quota.py --tenants "$tenants"
  done
done
```

Each JSON record includes tenant and grant counts, the expected transition mix,
elapsed time, model setup time, process peak RSS, nearest-rank p50, p95 and
p99 by operation and outcome, the runtime version and the Python in-memory
profile. The `quota-takeover-readback/1` workload counts every measured
operation, including receipt reads, in `transitions`. The workload elapsed
time includes fixture bookkeeping. Operation
buckets measure the model calls. Process peak RSS includes the interpreter
and fixture setup. The benchmark verifies the recovered receipt against the
permit expected from the input sequence before constructing its synthetic
observer record. At the end it verifies every grant and receipt, including
the terminal and reserved phases, the exact outstanding charges and permit
high-water mark. The `input_sha256` and `final_snapshot_sha256` values
identify canonical fixture snapshots before and after the workload. Snapshot
hashing and final verification run outside the elapsed workload interval.
The measurements exclude
PostgreSQL setup, I/O, real transaction contention, pooling and worker overhead.

## Reservation replay baseline

Run the extended serial fixture with `--workload quota-takeover-readback/2`.
Each tenant first exercises an ambiguous reservation that rolled back and
verifies the absent receipt. The workload then loses the acknowledgement
after a committed reservation, reads the exact receipt and verifies that
replay changes no grant, receipt or quota state. The takeover and final
readback checks also run. Version 1 remains the default. Each version tags
its canonical input and output fingerprints independently.

Three runs per size on Linux x86_64 with Python 3.14.10 produced identical
input and final snapshot digests within each size. The elapsed median
covers the serial in-memory workload. Peak RSS is the maximum of the
three fresh Python processes.

| Tenants | Transitions | Median setup (ms) | Median elapsed (ms) | Peak process RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: |
| 16 | 240 | 0.131 | 3.03 | 20.75 |
| 64 | 960 | 0.333 | 18.88 | 21.19 |
| 256 | 3,840 | 1.274 | 193.37 | 30.67 |

## Run readiness and evidence

Bind the benchmark to the reviewed adapter's actual reserve, dispatch intent,
observation, receipt lookup and ownership transitions. Use the approved
synthetic effect observer with no external effect. Record raw per-operation
outcomes and sanitized server statistics, then reconcile them with a final
read-only snapshot containing the epoch, spent grant uses, receipts, permits,
events and quota totals. Keep the exact migration manifest and final snapshot
digest with the results.

Before recording a PostgreSQL result, verify that the configured benchmark
target is the intended disposable cluster, that every client uses the ordinary
benchmark role, and that the reviewed adapter executes the same workload as the
model. Cluster failure testing, live effects and protected migrations require
their separate qualification. The current sandbox lacks PostgreSQL client
and cluster binaries, so the PostgreSQL runs remain pending.
