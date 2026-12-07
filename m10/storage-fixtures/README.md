# M10 enterprise storage transition fixtures

The typed Python interface is `writ-ledger-transition-fixture/1`.

D-051 permits isolated transaction and concurrency fixtures. This pure model consumes the semantics of the reviewed `LedgerStore`, `GrantLedger`, `ExecuteLedger`, and `TxFailure` contracts from `broker/src/store.rs`, with in-memory state as an explicit double. The model covers a single exact scope and one single-use grant, atomic reservation, idempotency conflicts, fenced ownership changes, durable dispatch intent, and unknown commit outcomes. [Broker storage contracts](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/broker/src/store.rs) · [Enterprise acceptance constraints](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/security/ENTERPRISE-READINESS.md#postgresql-acceptance-constraints)

Run from the workspace root.

```sh
python3 -B -m unittest discover -s m10/storage-fixtures -v
```

Both lost-commit branches have the same caller outcome. Tests may inspect the fixture state to assert which branch was simulated. A dispatch intent blocks reuse in the committed branch, and recording completion requires the fixture observer's exact matching record. The model has no worker, real authorization, effect API, database connection, or automatic recovery loop. Its ordered requests model the two serializations of competing reservations. Production acceptance still requires a PostgreSQL isolation and fencing design and live failure, load, migration and tenant-isolation campaigns with independent effect observations.

## Scoped quota and worker recovery

The separate `writ-tenant-quota-fixture/1` contract models a per-tenant
in-flight capacity shared across projects. A reservation checks idempotency,
grant use and quota together, and commits them as one state transition.
Losing a response leaves capacity charged only when that reservation was
durable. A reservation already present under the exact key can resume
without another unit. A confirmed effect releases capacity but cannot
replenish the grant or reuse the key for another attempt.

Each dispatch binds a unique fixture permit. A new epoch fences prior
workers. Recovery records unresolved intent without releasing quota or
enabling redispatch. Terminal confirmation requires matching synthetic
observer evidence. Owner epochs, grants and observer evidence are test
doubles. The model shares the broker's intended transaction boundaries and
does not execute the broker or its adapters.

Run the reproducible serial workload from the workspace root.

```sh
python3 -B m10/storage-fixtures/benchmark_quota.py --tenants 64
```

It measures in-memory fixture execution and reports outcomes, population,
quota profile, Python version and elapsed time. The workload allocates,
fences, resolves and refills capacity using synthetic evidence. Database
performance and effect safety require the reviewed design and live evidence
described in [the PostgreSQL contract draft](POSTGRESQL-CONTRACT.md).

The `writ-postgresql-migration-fixture/1` inventory model checks explicit
runtime/schema compatibility, same-store expansion versus staged
cross-dialect conversion, exact scope, and a canonical digest and record
count for each named synthetic authoritative stream. The `inventory_from_rows` builder derives these digests from fixture row
exports. Require all eight streams, including empty streams, and use an exact
tenant and project on every row. Supply a stable unique string identity and a
normalized JSON object for each payload. The builder rejects duplicate
identities, foreign scope, NUL and unpaired surrogate code points in text
fields and nested objects. It includes the scope and stream name in each
digest, and produces the same digest regardless of row or key order. Represent
sequence, permits, and receipt state in the normalized identities and
payloads. Reviewed real export and schema mappings are required before use
with a live store. Rollback planning verifies the retained source and the target
boundary and routes any changes admitted by a new writer to reviewed
recovery.

`WriterAdmission` implements the admission and reconnect contract in a
disposable SQLite staging database. Give it the exact reviewed inventories
and plan, then initialize at the fixture's starting fence. With no outer
transaction active on the caller-provided connection, recording an
already-decided admission and advancing the fence each run in a serialized
write transaction. Readback confirms the actual current fence and exact
migration binding. After losing a fence advance reply, use `read_current`
to discover the committed fence before deciding whether another advance is
appropriate. A later fence preserves the first admission, so lost
acknowledgements still route to reviewed write recovery. A failed write
leaves the prior absence observable. This fixture supplies durable
readback for the model. Production admission comes from the reviewed
PostgreSQL transaction, ownership gate and authorized writer control.

The quota fixture models acknowledgement loss while committing observer
reconciliation. On the committed branch, receipt finalization and quota
release are visible together. On the rolled-back branch, the charge stays
in place. `read_receipt` checks the current epoch, grant scope, idempotency
key and request digest before returning the observed phase. A key committed
under a different grant in the same tenant is an identity conflict even if
the requested grant has no receipt. Each tenant has its own key namespace.
Neither branch considers a dispatch-intent receipt eligible for redispatch.

The [PostgreSQL benchmark plan](POSTGRESQL-BENCHMARK.md) defines the disposable
cluster prerequisites, workload sizes, verification and measurement inputs for
the future adapter. The existing Python benchmark exercises the same quota and
receipt concepts in memory.

The [PostgreSQL candidate review](POSTGRESQL-CANDIDATES.md) records exact
local package-index entries, compatibility considerations and outstanding
measurement requirements for the server, client and Rust driver choices.

## Read-only preflight on an actual SQLite source

Run the source preflight from the repository checkout against a retained
SQLite ledger or a coordinated snapshot.

```sh
python3 -B m10/storage-fixtures/sqlite_preflight.py /path/to/ledger.sqlite
```

The preflight opens the database in SQLite's read-only mode and pins one
transaction for schema, integrity, referential, permit and inventory checks.
It compares the actual schema objects to the same versioned SQL definitions
used by the Rust SQLite ledger. It reports aggregate counts and a
deterministic commitment to every source table, including binary data and
SQLite's sequence counters. It does not print receipt identities, raw rows,
audit content or credential material. Keep the output with the source
migration evidence.

The `writ-ledger-6` receipt schema stores tenant and idempotency key alongside
the opaque request fingerprint, without a stored project. A nullable grant
label and the absence of the original request mean approval data cannot
supply project ownership for every receipt. The clock floor and refusal
audit are ledger-global. The preflight reports the number of unbound receipt
projects, counts by status and absent historical permits. Its first
unallocated permit is a translation of that SQLite ledger's last issued
number. Multiple source ledgers can allocate the same permit number and
require an explicitly reviewed collision-free mapping that preserves external
effect bindings.

PostgreSQL write conversion requires the independently established receipt
and global-state scope allocation, exact approvals and revocation mapping,
and a verified PostgreSQL target stage and inventory readback. Take the
source ledger, independent effect observations and any applicable companion
stores under the governed consistency boundary. The source census has no
target-write credentials and requires no changes to either writer's
admission.

Conventional verification covered real SQLite files using the production
schema, including existing Rust-run ledger artifacts with an unresolved
receipt and with approval and revocation history. Repeating the census
produced identical results and left the database file bytes unchanged.

## Prepare source tables for PostgreSQL binary COPY

```sh
python3 -B m10/storage-fixtures/sqlite_preflight.py --postgres-copy /path/to/ledger.sqlite
```

The optional conversion reads the same verified snapshot and visits all 42
tables, including `sqlite_sequence`. It preserves column order, exact source
row order, signed 64-bit integers, UTF-8 text, binary values and SQL NULL in
PostgreSQL's binary COPY format. PostgreSQL text cannot contain a NUL byte,
so encountering one fails the conversion. Each table's result contains its
ordered field names and target types, row count, byte count and SHA-256.
The CLI streams bytes into the hash and emits only commitments. The Python
API can feed a caller-owned staging sink; the consumer must discard prior
streams on any error and verify all results before permitting use.

The PostgreSQL 17.12 disposable suite imported and exported all 42 tables of
a conventional SQLite fixture using session-local staging tables. Every
export matched the converted table commitment. Independent SQL reads checked
UTF-8, the minimum signed bigint, binary bytes and SQL NULL. Read-only
conversion also completed on three retained Rust-created source ledgers,
with 30, 18 and 26 records respectively.

The COPY column types describe source staging. Target ledger transformation
still requires verified project assignment for unscoped receipts and audit,
collision-free external permit bindings, governed approval and revocation
mapping, and independent target inventory readback before activation.
