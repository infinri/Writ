# PostgreSQL migration admission

Apply `writer_admission.sql` as the staging schema owner to an empty,
disposable database. The schema owner seeds one exact tenant/project migration
binding with the reviewed source digest, staged digest and starting epoch.
The staged digest includes the target schema. Seeding uses a plain insert and
the scope primary key prevents replacement of an existing admission.

Use `record_admission` after the caller authorizes the exact migration.
`advance_fence` compares and advances the durable epoch in one row update.
Each function reports conflicts as an empty result and the caller must
consider a result durable only after commit. After uncertain delivery, open
a fresh transaction and call `read_admission` with the exact binding and
expected fence. For an uncertain fence advance, pass a null epoch to discover
the current value. A matching row with null `admitted_epoch` means absence.
An empty result means the binding did not match. Once recorded, the first
admission survives subsequent fences and matching retries. Exact replays
share the row lock through commit. A fence advance waits for that lock.
Callers should run one write operation per scope in a transaction. Report
lock timeouts, deadlocks and serialization errors as transaction failures.
An empty result reports a binding conflict.

When a caller needs to identify its exact fence advance after an uncertain
commit, use `advance_fence_with_receipt` and supply a stable operation UUID.
The scope, source and staged digests, predecessor, and successor are recorded
in the same transaction as the epoch update. An exact replay returns the
original receipt even after another advance. Reusing the UUID for a different
predecessor in the same scope returns no result. Use `read_fence_receipt` with
the original parameters in a fresh transaction after a lost reply. A current
epoch on its own cannot attribute the advance to that operation. Preserve the
caller operation UUID until the receipt can be reconciled.

The functions use invoker permissions and the migration schema and functions
revoke PUBLIC access. The protected service still owns role grants, source
and staged inventory verification, authoritative caller binding, and
cross-worker takeover. This migration is the database portion of the
admission contract. The Rust adapter below calls these functions.
The sections below describe the broker grant, reserve, dispatch and effect
reconciliation transactions layered on this admission. Governed deployment
isolation still requires qualification.

Run the conventional database checks against a fresh disposable deployment.

```sh
psql -X -v ON_ERROR_STOP=1 -f m10/postgres/writer_admission.sql
psql -X -v ON_ERROR_STOP=1 -f m10/postgres/test_writer_admission.sql
LC_ALL=C python3 -B m10/postgres/test_concurrency.py
LC_ALL=C python3 -B m10/postgres/test_fence_receipt.py
```

## Disposable PostgreSQL measurement

Debian PostgreSQL and client 17.12-0+deb13u1, libpq 17.12-0+deb13u1 and ICU
76.1-4 were extracted from official HTTPS archives after checking the
package-index SHA-256 values. No system package or service installation was
required. The cluster used an ordinary sandbox user, peer authentication,
a private Unix socket, no TCP listener, C locale, UTF-8, 16 MiB
`shared_buffers`, and default durable commit behavior. See the [package
candidate review](../storage-fixtures/POSTGRESQL-CANDIDATES.md).

One simple-query `pgbench` run per arm exercised admission and exact replay
on the same scope with 1,000 transactions per client. Eight clients all
contended for the same row. Both implementations processed all transactions.

| Replay implementation | 1 client transactions/s | 1 client mean latency | 8 clients transactions/s | 8 clients mean latency |
| --- | ---: | ---: | ---: | ---: |
| Unconditional row update | 1,951 | 0.513 ms | 2,740 | 2.919 ms |
| Shared replay lock | 6,788 | 0.147 ms | 16,120 | 0.496 ms |

For reproduction, seed a fresh scope with epoch 1 and invoke the following
same-scope query using `pgbench -n -c 1 -j 1 -t 1000 -f replay.sql`. Repeat
with `-c 8 -j 8` and a fresh seed.

```sql
SELECT admitted_epoch FROM writ_migration.record_admission(
    'benchmark', 'project', repeat('a', 64), repeat('b', 64), 1
);
```

The postmaster alone had 23,044 KiB RSS at idle after restart, and the
initialized cluster used about 40 MiB on disk. Two competing same-epoch
fence advances produced exactly one successor. A fast restart preserved
the resulting epoch and the first admission. These measurements cover the
SQL primitive and exclude the Rust driver, broker, client reconnect costs
and full enterprise workloads.

## Rust storage adapter

`writ-ledger-postgres` uses `postgres` 0.19.15 with
`postgres-native-tls` 0.5.3 and `native-tls` 0.2.18 on PostgreSQL
17.12. The synchronous native Rust driver matches the broker's synchronous
store interface. A libpq client would introduce an additional native database
client ABI and runtime inventory. The selected TLS implementation uses
platform TLS, including system OpenSSL on Linux. The lock derives from the
authenticated PostgreSQL driver trial and adds the broker's existing
dependencies. It is independent of the approved root dependency lock.
Enterprise release dependency review and shipped native TLS inventory remain
required.

The adapter requires one explicit TCP host, database and login, TLS 1.2 or
later, a deployment CA and SCRAM channel binding. It requires a writable
session for recovery reads, refusing read-only endpoints. It retains a dedicated connection and applies fixed
connection options for synchronous commit,
search path, and lock, statement and idle transaction timeouts. Server
configuration must enforce its side of TLS and SCRAM. Connection
configuration, passwords, SQL text and server error details stay out of
adapter diagnostics.

The runtime ledger, controlled effect adapter and dispatch bridge reconnect a
closed session before a later transaction using the original hostname, trust
root, database and login. An idle connection loss can first surface at the
next operation. The owner recovers an uncertain write through its existing
receipt, grant or effect discovery path. Connection recovery never replays
a transaction body, changes the epoch or moves a request to another login.

`MigrationStore` executes admission and UUID-bound fence advances in explicit
read-committed transactions. Read-only operations and conflicting writes
end with rollback. Successful mutations issue commit, and a failed commit
is reported conservatively as outcome unknown.
After a lost reply, a caller can reconnect and read admission or discover
the exact UUID and predecessor in one snapshot with the current epoch.
Discovery requires the original inventory binding. Epoch advancement alone
does not prove the operation committed.

Install `ledger_foundation.sql` after the admission schema. Provision
`writ_ledger.scope_role` through the deployment authority with the exact
tenant, project and database login identity. The runtime role needs only
schema usage and execution of the three public-facing ledger functions.
The runtime role must have no membership in the owner or migration role and
no direct ledger table privileges. On production deployments use a dedicated
non-login SQL owner for the schemas and functions. The fixture uses its
disposable cluster's owner. Restore qualification must independently verify
role bindings before admitting restored writers.

`PostgresLedger` implements the broker's trusted-time and audit
`LedgerStore` interface, including access through a shared reference.
A write locks its admitted scope before checking the durable epoch and
runtime login binding. Clock floors retain nanosecond precision and only
advance. Audit events allocate sequence numbers under the same scope lock.
The runtime database role binding supplements governed service
authorization. The later migrations in this guide implement grant
consumption, broker reservation, effect dispatch and observation, pending
receipt reconciliation and historical SQLite conversion.
The SQL migration fence does not fence an external effect that was already
in flight.

Run the pinned isolated Rust checks and the conventional database fixture
with the verified PostgreSQL and TLS runtime on the path. The fixture creates
a disposable private cluster and CA, binds only to loopback, and deletes its
generated credentials and cluster at exit. An alternate local port can be set
with `WRIT_M10_TEST_PORT`. Set `WRIT_M10_TEST_BENCHMARK=0` to run the
functional and restart cases without timing the contention workload.

```sh
cargo fmt --manifest-path m10/postgres/Cargo.toml --check
cargo clippy --locked --manifest-path m10/postgres/Cargo.toml --all-targets -- -D warnings
WRIT_M10_TEST_PGBIN=/path/to/postgresql/17/bin m10/postgres/tests/run-disposable.sh
```

### Rust driver results on the disposable instance

Pinned Rust 1.99.1 debug build, PostgreSQL 17.12, synchronous commits,
TLS with SCRAM channel binding, and 16 MiB shared buffers. The initial
local run passed six functional cases, the contention measurement, the
post-restart durability case, and the retained SQL and Python tests.
The Rust functional cases cover wrong CA and hostname, migration replay
and fresh discovery, competing fences, rollback after a receipt insert
fails, exact discovery after a deferred commit failure, and role-bound
clock and audit fencing. The restart case reconnected and read the exact
receipt and nanosecond time floor in 132.6 ms. An independent SQL query
verified the resulting audit entries and their order.

| Clients replaying one admitted row | Transactions | Transactions/s | Mean | p95 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 1,000 | 2,189 | 0.454 ms | 0.629 ms |
| 8 | 8,000 | 3,604 | 2.145 ms | 3.485 ms |

The client test process peaked at 16,240 KiB RSS. The restarted idle
postmaster used 24,280 KiB RSS excluding backend processes. The initialized
database directory used 40,008 KiB. This shared-sandbox run measures
admission replay through the Rust adapter. It leaves enterprise transaction
mixes, backend peak memory, cold recovery campaigns and qualification open.


The follow-up run passed eight Rust functional cases, including refusal of
a read-only login and rollback after an admission function returns no row.
The latter case verified by SQL that the would-be audit side effect did not
persist. The retained SQL and Python checks, contention measurement and
restart case also passed. The same workload reached 1,528 transactions/s
with one client (0.652 ms mean, 0.891 ms p95) and 2,925 transactions/s with
eight clients (2.582 ms mean, 5.934 ms p95). Client peak RSS was 16,100 KiB,
restarted postmaster RSS excluding backends was 24,180 KiB, and the data
directory used 40,024 KiB. Exact state readback after restart took 171.7 ms.
Both runs shared the sandbox with other development workloads.

## Enterprise accounting and receipt recovery

Apply `enterprise_accounting.sql` as the schema owner after the ledger foundation.
Provision tenant quota and exact `takeover_role` bindings through the governed
deployment authority. A takeover login needs USAGE on `writ_ledger` and EXECUTE
on `advance_accounted_fence` and `read_accounted_fence`. It needs no raw table
privileges, migration role membership or worker role membership. The runtime
login may receive EXECUTE on `read_execution_receipt` under its existing scope
binding. Authority rows and counters remain private to the schema owner.

Tenant-wide identity and unique permits are database constraints. Receipt writes
derive and update the quota charge in the same transaction. Reserved, dispatched
and unknown receipts charge one unit. A terminal receipt releases its unit and
retains its identity and any permit. Dispatch requires a permit and the
transition out of reservation is the only operation that can assign one.
Reconciliation and observation preserve the permit and terminal statuses
cannot change. Staging can represent historical terminal and unknown
receipts with no permit. The protected converter must verify those source
records before staging them. Transactions that write execution receipts must
lock the admission row and tenant quota before receipt DML, and acquire the
permit allocator after those locks if needed.

`TakeoverStore` advances an admitted scope and writes the UUID-bound ownership
receipt and quota accounting together. It locks the tenant quota, counts active
receipts across all its projects, and checks the maximum retained permit across
all tenants against the durable allocator while holding its shared lock. Inconsistency aborts the
entire transaction. A database trigger checks the takeover login on every
enterprise fence receipt, including writes through the older migration function.
An enrolled tenant cannot commit a bare fence advance or replace its admission
binding. Exact replays return the original
counts, and a fresh connection can discover them with the current epoch after
uncertain delivery. `PostgresLedger::discover_execution` retrieves a receipt by its
original idempotency key and canonical `sha256:<64 lowercase hex>` broker
fingerprint within the caller's exact project and fence. Migration inventory
digests retain the separate bare-hex representation. A missing match leaves the effect outcome unestablished.

The disposable PostgreSQL 17.12 run passed eight existing Rust functional
cases, six enterprise Rust functional cases, both restart checks, SQL
installation and quota rollback checks, and cross-project quota contention.
The contention case held the first project's transaction open and verified
that a second project waited for the tenant quota lock, then refused the
second receipt when capacity was exhausted.

The accounted takeover workload used 5,000 durable receipts across eight
projects in one tenant, with 2,500 outstanding. Each measured cycle read
the current fence, committed an accounted successor for the same project,
and retried conflicts. The TLS fixture used pinned Rust 1.99.1 in debug
mode, synchronous commits, 16 MiB shared buffers, and the shared sandbox.

| Contending clients | Committed takeovers | Cycles/s | Cycle p95 |
| --- | ---: | ---: | ---: |
| 1 | 100 | 411.9 | 3.873 ms |
| 8 | 800 | 99.1 | 322.074 ms |

The restarted postmaster used 24,000 KiB RSS excluding backends. The data
directory used 42,724 KiB with the benchmark inventory and receipts.
The original migration/audit restart readback, including TLS reconnection,
took 251.5 ms.

The final run with the global permit check and receipt transitions passed
15 live functional cases, two restart checks, both benchmark cases, and the
SQL and Python database tests. The same 5,000-receipt takeover workload
measured 422.5 cycles/s at 3.948 ms p95 with one client and 135.0 cycles/s
at 291.177 ms p95 with eight. After restart, TLS reconnection and exact
readback took 151.6 ms. The postmaster used 24,176 KiB RSS excluding
backends, and the data directory used 42,648 KiB.

The global-permit regression stages an out-of-range permit in another tenant,
confirms that accounted takeover rolls back without leaving a fence receipt,
and removes the corrupt fixture before the benchmark. The live SQL tests
also passed dispatch permit, invalid transition, terminal immutability, and
legacy receipt cases. A fresh PostgreSQL 17.12 run with those checks
completed 422.5 accounted takeover cycles/s at 3.948 ms p95 with one client
and 135.0 cycles/s at 291.177 ms p95 with eight clients. The work was the
same 5,000-receipt synthetic workload described above.

## Dependencies of the Rust reservation transaction

The broker's existing `GrantLedger::reserve` calls the broker's
`ReserveRequest` checks on facts read from the authoritative database inside
T-reserve. The Rust PostgreSQL adapter provides transaction ownership and
project admission. Each supported route needs authoritative readers and
coordinated writers for the facts it uses.

- J-3 ingress revocations for the exact sealing key ID and its material
  digest, checked even when an existing receipt resumes.
- Scoped active acceptance policy and effect-kind prerequisites, current
  workflow state, and the latest promotion binding. Apply the existing
  broker prerequisite checks before a new reservation or a resume.
- A grant's binding, expiry, consumption, provenance, legacy markers, and
  the protected approval request, decision and consumed challenge that
  created the grant. Revocation checks also cover the approver's active
  credential, subject and applicable role assignment.
- Tenant-wide idempotency identity and quota, within the project-bound
  runtime authorization model. The caller's authorized project controls
  access to receipt data. A conflicting key from another project must
  leave its details private and leave consumption and quota unchanged.

PostgreSQL must read those facts under the same transaction and coordination
rules that serialize their authoritative writers and revocations. A separate
SQLite connection or a caller-supplied snapshot cannot provide that
ordering. The ordinary M4-backed route commits grant use, quota charge,
receipt and its event together under the current fence. Accounted takeover must reconcile the same persisted receipts and
charges before advancing the epoch. Effect authority and observed outcomes
continue to require the governed adapter integration.

## Fenced observation and takeover contention

The Rust observation entry point accepts the broker's sealed `Observation`.
The PostgreSQL transaction checks the observer login's admitted scope, inventory
digests, owner epoch, tenant, project, idempotency key, request fingerprint and
dispatched status. It records the original immutable permit and observed outcome
in an event and releases the charge in the same commit. If event insertion
fails, the receipt remains dispatched and its charge remains outstanding.
Provisioning EXECUTE on this routine belongs to protected observer integration.
The ordinary migration and takeover logins need no observer privilege.
Live SQL coverage includes a wrong project, stale epoch, wrong fingerprint,
invalid status, duplicate event rollback, terminal replay and quota readback.
The broker-to-observer production path still requires the governed effect adapter.

The takeover adapter prepares its two statements once per connection. Exact
discovery joins the scope, role, quota and receipt records in one snapshot.
The measured PostgreSQL 17.12 run retained synchronous commit, per-takeover
charge and global permit checks, UUID replay and the 5,000-receipt fixture.
A fresh baseline on the prior source measured 365.8 cycles/s at 4.033 ms p95
with one client, and 126.9 cycles/s at 304.436 ms p95 with eight on one project.

| Clients | Projects | Committed | Rejected attempts retried | Cycles/s | Cycle p95 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 100 | 0 | 553.6 | 2.610 ms |
| 8 | 1 | 800 | 3,910 | 161.6 | 212.278 ms |
| 8 | 8 | 800 | 0 | 308.7 | 42.060 ms |

Separate projects share one tenant quota in the third run. The same-project
run performs fresh discovery after each lost predecessor race. Cycle latency
includes those retries. Timing excludes connection setup and includes synchronous
commit. These are synthetic takeover workloads on the shared development sandbox.

The Rust reconciliation scan requires the broker's exclusive hold. Its
read-only PostgreSQL snapshot returns only dispatched and unresolved receipts
in the admitted project, including historical receipts without a permit.
The write transaction checks the complete scanned key, fingerprint, status and
permit set under the scope and tenant locks. Any intervening dispatch, stale
status, partial list or repeated key aborts the whole transaction and requires
a fresh scan. The version header also covers an empty scan and prevents
mixed-version clients and databases from applying an older broad sweep.
Broker-evidenced receipts become terminal. All other scanned dispatches become
unknown and remain charged. Each transition records its evidence class and
original permit. A repeat scan of unchanged uncertainty records no new events.

The PostgreSQL 17.12 SQL cases exercise stale ownership, private projects,
legacy missing permits, duplicate and mismatched proofs, whole-batch rollback,
terminal outcomes and charge release. Executing the broker's scan and write
around an independent effect observation still requires exclusive coordination
across all workers for the entire interval. Provisioning reconciliation
privileges and connecting the protected effect observer remain gated.

## Pending approval request transaction

Apply `approval_requests.sql`, `ordinary_approval_context.sql`, `approval_expiry.sql` and `approval_window.sql` in order. The writer accepts only canonical UTC creation and expiry times with a positive interval.
A malformed historical window is excluded from ordinary pending replay and expiry, preserving its source and allowing other due requests to expire. The Rust
`record_approval_request` entry binds the validated approval request to
the connection's tenant, project, exact admission and ownership epoch.
It stores the broker's canonical display context, its fingerprint and
trusted timestamps. Creating a request records one `request_created`
audit event with the request fingerprint, governing policy digest and
provenance version in the same transaction. The general clock/refusal
audit operation cannot emit this event class.

Replay within the project returns the original status and keeps the
display context, including after denial. A global request ID already
owned by another project discloses no request status. Losing the fence
or failing to write the audit rolls back creation. Two concurrent
workers recording the same request see one creation and one replay.

The ordinary writer requires the v1 display context and its canonical-byte
digest to match the request, scope, policy and timestamps. Delegated-session
and stopped-recovery contexts require their own admitting owner. A replay
checks the stored pending context and creation event before returning its
status, including records written before this upgrade. Historical bytes are
preserved. The upgrade retains the writer's existing EXECUTE grants.

`PostgresLedger::expire_pending_approvals` expires due ordinary requests in
one fenced project transaction. It reads the project's existing trusted-time
floor and the database verifies that observation again before writing. The
exact nanosecond at a deadline is due. A changed request and its audited
expiry, request ID and supporting floor commit together. Concurrent sweeps or
retries after an uncertain reply can rediscover the terminal status through
the existing request writer. Historical, delegated and separately governed
records lack ordinary live authority and remain outside this sweep.

The scoped maintenance login requires the ordinary request writer and EXECUTE
on `expire_pending_approvals(text,text,text,text,bigint,text)`; the migration
grants neither to PUBLIC. The operation returns only the newly expired count.
A missing trusted-time floor refuses the Rust entry. Human ceremonies, challenge
expiry, current grant and revocation checks still require their admitted authorities.

The creation transaction creates pending records only. D-066 extends the D-042
M4 ceremony to the fenced PostgreSQL ledger for ordinary approvals. Its scope
and deployment requirements appear below. Governed reservation and dispatch
retain the current ingress key and policy checks.

The fenced failure-audit transaction records the broker refusal, lifecycle
transaction and stage, sanitized category and code, definite progress,
furthest possible progress and unknown-outcome flag together. The live Rust
case exercised an uncertain effect, failed insertion of its audit detail,
and a stale writer. SQL readback after restart confirmed that exactly one
complete, scope-bound audit record survived.

## Upgrade a verified staging copy

Fresh stages start with `writer_admission.sql`, `ledger_foundation.sql` and
`enterprise_accounting.sql`, which match checkpoint `36eaca1`. On a verified,
isolated copy of that checkpoint's database, install `enterprise_lifecycle.sql`,
`scanned_reconciliation.sql`, `observed_permit.sql`, `approval_requests.sql`, `ordinary_approval_context.sql`, `approval_expiry.sql` and `approval_window.sql`
as the staging schema owner to add the scoped execution and request transactions.
Each file runs in a transaction. After a failure, inspect the schema to identify
which file committed before retrying. The disposable installation in
`tests/run-disposable.sh` also installs the key, reservation, policy and audit
functions. Earlier intermediate development schemas require separate inventory
verification.

The PostgreSQL 17.12 fixture seeded prior receipts, quota, audit and explicit
function privileges before applying the migrations. Data and prior grants
survived. Existing workers received no new mutation privileges. The migrations
retain historical ownership records. The target inventory must be recomputed
and independently verified against the changed schema; activating a writer for
that target requires the governed migration binding and recovery procedure.

## Convert staged execution receipts

Within a conversion transaction, load the exact SQLite source tables (42 for v6, 45 for v7) as
session-local tables and verify their COPY readback against the pinned source
inventory. Load the independently verified receipt assignments in a temporary
table with these columns.

```sql
CREATE TEMP TABLE receipt_assignment (
    source_ledger text, tenant text, idempotency_key text, fingerprint text,
    project text, source_permit bigint, target_permit bigint
) ON COMMIT DROP;
```

Run `stage_execution_receipts.sql` in that transaction. It checks exact
coverage, source ledger identity, receipt fingerprint and historical permit.
A missing historical permit stays absent. Each row carries its original
status and grant label into the target schema's receipt constraints. Duplicate
tenant/key and target permit assignments abort the transaction. Read
`pg_temp.staged_execution_receipt` before transaction completion to verify
the projection and bind it to the target inventory.

The migration coordinator supplies authenticated assignments and verifies
permit uniqueness across source ledgers and existing effects. Writer
admission, grant migration, global audit and clock scope assignment, durable
target installation and independent inventory verification remain separate
requirements.

The same script cross-checks each historical grant-backed receipt against
its grant-use event and the source grant's consumption count and limit.
`pg_temp.staged_grant_use` retains each linked event's source sequence,
label, scope and receipt key. Use this readback when binding the converted
history. The protected ceremony and revocation records still govern whether
a grant is currently executable.

### Publish a recoverable COPY archive

Run the source census, then supply the independently retained
`source_rows_sha256` for the migration snapshot. In an owner-private
staging directory, the following command publishes one tar containing
`manifest.json` and the 42 PostgreSQL binary COPY streams.

```sh
python3 m10/storage-fixtures/sqlite_copy_archive.py source.sqlite private/source.tar \
  --expected-source-rows "$reviewed_source_rows"
```

The command reads one SQLite transaction and prints the archive SHA-256
after syncing the file and its directory. Files are staged privately.
Retrying after a lost response accepts an existing byte-identical archive.
A changed source or conflicting destination refuses publication. Retain the
original source or its frozen backup for retry. The manifest specifies
column names, PostgreSQL types, row counts and stream digests for independent
target readback. Scope and permit mappings, the destination inventory and
writer admission still belong to their respective migration steps.

Abrupt process termination can leave a private `.writ-copy-*` staging file.
Only the named, verified destination is a migration input. Keep orphaned
staging files private and dispose of them with the migration scratch data
once all publishers using that private directory have stopped.

### Load and recover an isolated PostgreSQL source stage

Use the dedicated staging owner in the intended isolated database. Set
`PGHOST`, `PGDATABASE`, `PGUSER` and, if needed, `PGPORT`. TCP uses libpq
hostname and CA verification with required channel binding. An explicit
Unix socket directory uses the local server's configured authentication.
Use libpq's trust root and private credential configuration for that endpoint.

```sh
python3 -B m10/postgres/load_sqlite_archive.py private/source.tar \
  --expected-archive "$reviewed_archive_sha256" \
  --expected-source-rows "$reviewed_source_rows"
```

The loader snapshots the owner-private archive, verifies the archive digest,
source commitment, schema and COPY manifest, then creates a private durable
schema. In one PostgreSQL transaction it checks all table types, row counts,
ordered binary readback digests and role privileges before committing the
source and staged-inventory binding. A staging login with default grants
that would expose the stage is refused. Scratch storage holds a private
archive copy and the current table's input and readback streams.

The JSON result gives the schema, source rows digest, archive digest and
staged inventory digest. Use `--expected-stage "$staged_inventory_sha256"`
when the independent staged commitment is available. Exact retries verify
the existing durable stage, including after a lost commit response. Changed
data, schema or privileges fail verification and preserve the existing
stage. Concurrent exact loads serialize on the same stage. This schema
contains source columns and preserves original COPY order. The verified
scope and permit assignments, runtime transformation and protected admission
are subsequent operations.

The receipt projection also stages historical SQLite reconciliation records
in `pg_temp.staged_reconciliation`. Each record carries its source sequence,
matching receipt event sequence, mapped scope, both permit identities, outcome
and original evidence classification. The transaction rejects missing event
bindings, mismatched permits, invalid evidence and histories inconsistent with
the final receipt. Historical source records carry no target writer epoch.

### Export mapped PostgreSQL receipt history

Use the isolated staging role and a database with the reviewed execution
receipt schema installed. The migration coordinator supplies an owner-private
UTF-8 CSV file and its independently verified SHA-256. The header is
`source_ledger,tenant,idempotency_key,fingerprint,project,source_permit,target_permit`.
Each input receipt requires exactly one assignment. Unquoted empty permit
fields preserve absent historical permits.

```sh
python3 -B m10/postgres/convert_receipts.py private/source.tar private/assignments.csv private/receipts.tar \
  --expected-archive "$reviewed_archive_sha256" --expected-source-rows "$reviewed_source_rows" \
  --expected-stage "$reviewed_stage_sha256" --expected-assignments "$reviewed_assignments_sha256"
```

The converter verifies all 42 source tables and their stage commitment,
retains their locks through transformation, and exports four ordered binary
COPY streams for historical receipts, the complete receipt journal, grant uses
and reconciliation events.
The archive manifest binds the SQL projection, assignment file and source
stage to the exported bytes and column order. Exact retries recover the same
owner-private archive. Merging source ledgers, installing target authority
rows and admitting writers require their respective migration bindings.

### Reconcile a disjoint target allocation and tenant quota baseline

Add `--target-accounting private/accounting.json` and
`--expected-target-accounting "$reviewed_accounting_sha256"` to the receipt
export command. The migration coordinator supplies the owner-private UTF-8
JSON input with the following fields. The example uses six prior source
allocations, even though its largest retained receipt permit is four.

```json
{
  "contract": "writ-migration-accounting-input/1",
  "stage_sha256": "<verified source stage digest>",
  "assignment_sha256": "<verified assignment digest>",
  "prior_inventory_sha256": "<independently verified target inventory digest>",
  "quota": [
    {"tenant":"tenant","quota_limit":5,"prior_outstanding":2,"expected_outstanding":4}
  ],
  "allocator": {"prior_next_permit":41,"expected_next_permit":47},
  "permit_ranges": [{"source_first":1,"source_last":6,"target_first":41}]
}
```

Version 2 retains the four historical streams and adds three ordered binary
COPY streams for tenant charges, the allocator and the exact permit mapping
ranges. Every source receipt tenant requires an explicit quota baseline. The
converter verifies both the source status count and the projected generated
charge against the expected outstanding total and quota limit. A tenant with
no source receipts may carry forward a supplied baseline. The target ranges
must cover the contiguous disjoint append beginning at the prior allocator;
their source ranges must cover every issued source number through the durable
SQLite counter. Ranges can be permuted. Retained receipt assignments must
agree with those ranges. Absent historical permits stay absent.

The input digest binds the supplied target inventory identity, quotas and
allocator values. The staging transaction reads the verified source and
writes temporary projections. Verification of the actual target inventory,
authorization of those values and mappings and fenced installation against the
same target state remain migration integration responsibilities. Use the
controlled source-set comparison below for multi-ledger reconciliation.

### Map the approval request and its creation audit

Pass `--include-approvals` to the receipt conversion command to produce the
version 3 projection. It can accompany the existing target-accounting
inputs. Existing commands retain their version 1 or 2 output. Version 3
adds two binary COPY streams in the same verified source-stage transaction:

- `staged_approval_request` carries the target table's eight columns. It
  preserves the exact displayed context text, its SHA-256, request scope,
  timestamps and original pending, denied, approved or expired status.
- `staged_request_creation` carries the source approval-event sequence,
  request ID, scope, effective time, original request and policy bindings,
  and provenance version. It requires exactly one matching creation event
  for every request and refuses unmatched events or human-authority fields
  on the automatic creation event.

The input context digest and the displayed request, scope, times, policy
and fingerprint must agree with their stored records. The manifest binds the
additional projection SQL and each ordered stream. Conversion only writes the
private migration archive. Preserving historical approval status grants no
authority. Target audit-sequence allocation, validation of decision/challenge
and grant lineage, current credential and role revocation, and fenced target
installation remain required before admitting a writer.

### Install a scoped historical projection before writer admission

Apply `history_projection.sql` after `writer_admission.sql` on the coordinator. The installation stores one JSONB document protected from direct installer writes per tenant/project in `writ_migration.historical_projection`. Records retain their stream names, original COPY order, text, integers, booleans, nulls and scope. Versions 1, 3 and 5 with only the scoped receipt, event, grant-use, reconciliation, approval and revocation streams are supported up to 16 MiB of member data. A wildcard/global record, mixed scope, accounting or effect stream, different projection SQL or unknown version fails the entire operation.

Set `PGHOST`, `PGDATABASE`, `PGUSER` and the target connection's authentication and trust settings. Remote connections require verified TLS and channel binding. With the independently pinned private converter output, inspect the exact prospective records on PostgreSQL 17.12.

```sh
python3 -B m10/postgres/install_history.py inspect private/approvals.tar \
  --expected-archive "$reviewed_projection_archive_sha256" \
  --tenant "$tenant" --project "$project" --epoch "$expected_epoch"
```

A separate deployment authority verifies the source rows, staged inventory, assignment and archive identities, projected rows and their canonical PostgreSQL `records_sha256`. The authority independently verifies the target cluster and database, exact scope, migration bindings and epoch, durable absence of admission, and an empty historical slot. The following owner query supplies the digest of the target identity and admission row for that independent comparison.

```sql
SELECT writ_migration.history_target_sha256(a)
FROM writ_migration.writer_admission a
WHERE (a.tenant,a.project)=(:'tenant',:'project') AND a.admitted_epoch IS NULL;
```

The function owner requires access to `pg_catalog.pg_control_system()` for the native cluster identity. The owner then inserts the approved tuple and grants only the dedicated login's scoped installation entry point. Use bound `psql` variables. The historical installer needs database connection and temporary table privileges. It needs no direct table grants. The plan is deployment-owned and carries a single login, target, archive and records commitment.

```sql
INSERT INTO writ_migration.history_install_plan
    (tenant,project,installer,target_sha256,archive_sha256,records_sha256)
VALUES (:'tenant',:'project',:'installer',:'target_sha256',:'archive_sha256',:'records_sha256');
GRANT USAGE ON SCHEMA writ_migration TO :"installer";
GRANT EXECUTE ON FUNCTION
    writ_migration.install_historical_projection(text,text,text,text,bigint,text,jsonb),
    writ_migration.recover_historical_projection(text,text,text,text,bigint,text,jsonb) TO :"installer";
```

Run the same operator command as the named installer with `install` in place of `inspect`. It locks the scope's admission record, verifies the reviewed plan on the target, and publishes the complete document in one transaction. After an uncertain response, reconnect and repeat the exact command under the same fence. Replay compares the retained rows and all commitments. After admission or an epoch advance, use `recover` with the original epoch and archive. Its read-only database function checks the stored document and commitments against the original target identity and the retained authorization for the login. A changed plan, damaged history or wrong archive fails recovery. Native recovery includes both migration tables. The target cluster and database OID commitment requires a fresh owner decision for installation on a different restore target.

The document supplies historical evidence only. Active receipts, quota and allocator state, effects, grants, identity enrollment, current revocation and writer admission belong to their existing authorities. The source-set operator below handles multi-source historical projections. Production cutover requires the applicable migration and custody authorities.

### Merge scoped history from several SQLite ledgers

Export each historical projection using the converter above, adding
`--source-ledger "$ledger_id"`. The converter checks this 32-character
lowercase hex identity against the locked SQLite metadata in the verified
PostgreSQL stage. Store the version 6 projection as
`private/projections/<ledger_id>.tar`. This mode supports the historical
receipt, approval and revocation streams; select the required streams during
conversion. Separate reviews govern accounting and controlled-effect evidence.

Prepare a private plan with one entry per source ledger. Pin its exact bytes
independently. Each projection digest covers its source stage, original
archive, scope and permit assignments, and the selected history streams.
For each source, list the exact source sequence numbers of global revocations
whose historical records have been approved for inclusion in this scope.
The list must be sorted and unique. Missing or additional allocations fail
verification. Scoped events must already match the plan's tenant and project.

```json
{
  "contract": "writ-historical-source-set/1",
  "tenant": "tenant",
  "project": "project",
  "sources": [
    {"ledger":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","projection_sha256":"<first projection SHA-256>","global_revocations":[1]},
    {"ledger":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee","projection_sha256":"<second projection SHA-256>","global_revocations":[]}
  ]
}
```

```sh
python3 -B m10/postgres/install_history.py inspect private/source-set.json \
  --source-directory private/projections --expected-archive "$reviewed_plan_sha256" \
  --tenant "$tenant" --project "$project" --epoch "$expected_epoch"
```

The operator verifies 2–64 different source ledgers, every projection pin,
and the aggregate archive size limit of 16 MiB plus 64 KiB of tar overhead.
The source and stage commitments each hash a domain string and the sorted
ledger/digest pairs as compact, sorted-key ASCII JSON. The domains are
`writ-history-sources/1` and `writ-history-stages/1`. The plan digest binds
the full set and allocations. Review the resulting source, stage, archive
and records commitments and apply the same independent installation plan,
scoped login and pre-admission checks as for a single archive.

Every installed record retains its source ledger. Per-stream order is by
source ledger and original COPY order. This preserves source-local event,
grant and challenge references even when sequence numbers overlap. The
operator rejects duplicate target receipt keys and target permits across
the entire set. Historical global revocations retain their original wildcard
tenant and project in `source_tenant` and `source_project`. The chosen
scope controls access to that historical copy. The whole set commits
atomically through `install`; `recover` verifies it with the original
inputs and epoch. These commands do not provision active roles, move quota
or allocator state, or reissue effects or grants.

### Reconcile controlled effects, quotas and permit ranges across sources

Use the complete coordinator schema and the separate controlled effect sink.
The coordinator observer needs database TEMP, `pg_control_system()` and SELECT
on `writer_admission`, `permit_allocator`, `tenant_quota`, `takeover_sink`,
`execution_receipt`, `promotion_receipt` and `m4_grant_use`. The sink observer
needs `pg_control_system()` and SELECT on `writ_effect_sink.scope`,
`dispatch_binding` and `permit`. Both commands use the explicit PostgreSQL
host, database, login and TLS settings described for the historical installer.

1. At the target coordinator, run `python3 -B m10/postgres/reconcile_source_set.py baseline`.
   Retain the digest of the complete target accounting and identity namespace in
   that database. Set each source's accounting input `prior_inventory_sha256` to
   this digest. Set the first source's prior allocator and quotas to the observed
   values. For each subsequent source, carry forward the preceding allocations
   and charges for its tenants.
2. At the separate, quiesced destination sink, run
   `python3 -B m10/postgres/reconcile_source_set.py sink private/sink.json`.
   Retain the independently verified file and its digest. It commits the native
   database identity, scope mappings, occupied permits and idempotency identities,
   including issued dispatch bindings with no final outcome. Every affected sink
   scope must have stopped accepting work and match its coordinator admission,
   epoch and sink identity. Observe both stores under the deployment's coordinated
   consistency boundary and recheck them before any separately authorized cutover.
3. Use the converter with `--target-accounting` and `--controlled-effects` for
   each stopped SQLite ledger and its corresponding stopped controlled effect
   owner. Retain each private version 4 (or version 5 with revocations) projection
   as `<source-ledger-id>.tar` and independently verify the two source commitments.
   The plan lists 2–64 distinct sources in their assigned allocation order.

```json
{
  "contract": "writ-accounting-source-set/1",
  "target_sha256": "<coordinator baseline>",
  "sink_sha256": "<destination sink inventory>",
  "sources": [
    {"ledger":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","projection_sha256":"<first archive>","controlled_sha256":"<first controlled owner>"},
    {"ledger":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee","projection_sha256":"<second archive>","controlled_sha256":"<second controlled owner>"}
  ]
}
```

```sh
python3 -B m10/postgres/reconcile_source_set.py reconcile private/accounting-set.json \
  --expected-plan "$reviewed_plan_sha256" --source-directory private/projections --sink private/sink.json
```

The coordinator rechecks its baseline in one repeatable-read snapshot, decodes
each bounded binary COPY archive and verifies the entire source and target
allocation intervals, including issued numbers with no retained receipt.
Receipt keys must be disjoint across all sources, prior execution and promotion
receipts, prior grant spends and destination sink identities. Quota checks
recompute cumulative charges from receipt statuses. Controlled observations
must resolve to the exact source and target permits, scope, key and request
fingerprint; target terminal results require corresponding independent evidence.
Readback recreates each original controlled owner's digest in its original
permit order. The result reports confirmed effects, unresolved receipts,
additional outstanding charges, the next permit and a replayable comparison
digest. Missing evidence keeps an unresolved receipt outstanding. The tool
rolls back its temporary working tables. Active rows, writer admission,
dispatch, grants and settlement remain with their respective authorities.

### Broker key registry and revocation

After the ledger foundation, install `key_registry.sql` as the schema owner.
`&PostgresLedger` implements the broker's J-3 `KeyRegistry` and
`KeyRevocations` contracts. The registry stores key IDs, purposes and
domain-separated material digests. Key material stays in the protected key
source. Each revocation records its ordering sequence, original reason, OS
peer, database login, admitted tenant/project and ownership epoch. A replay
preserves the original row. A material revocation also covers a future ID
or another purpose. A stale fence or unavailable database refuses lookup.

Within one ledger database, IDs and digests have ledger-wide uniqueness and
revocation scope. Grant only `key_revoked` to admitted runtime workers. The
separate registry custodian requires `admit_key` and `revoke_key` and the
usual admitted scope and fence. Direct table access stays with the schema
owner. Schema installation grants no routine to PUBLIC.

The T-reserve terminal replay reader in `sealed_receipt.sql` calls
`key_revoked` in READ COMMITTED
and holds its scope and registry locks through its own commit. Another
admitted project's revocation waits for this read. The standalone broker
lookup establishes current status only for the duration of the call.
The real broker `GrantService::reserve` verifies the request, evaluates its
policy and checks the exact tenant, project, idempotency key, fingerprint and
grant binding before returning an observed outcome. Conflicts disclose no
other receipt contents. This path also preserves reconciliation-required for
an already dispatched or uncertain receipt. New reservations and resumes
use the live policy and typed ALLOW path below. A replay issues no permit or
effect. Dispatch and protected promotion recheck their keys and authority in
their respective transactions.


### Live acceptance requirements at reservation

Install `acceptance_policy.sql` after the ledger foundation. The governed
deployment must bind policy custodians to an admitted tenant/project in
`acceptance_policy_custodian` and grant them the publish routine. Runtime
workers need only the scoped prerequisite reader. The broker's
`GrantService::activate_acceptance_policy` authenticates the existing
`ActivateAcceptancePolicy` operation, validates its full kernel requirements
and kind/state prerequisites, and supplies the current trusted time and
operator provenance. Each revision records that evidence, SQL login and
ownership epoch. A stale expected revision refuses, and repeating the exact
successor reads back its original revision. An earlier revision cannot take
effect again by replay after an intervening change.

Fresh reserve and resume read the live prerequisite set in the same
read-committed transaction as seal and receipt checks. Policy publication,
ownership changes and consumers share the admitted scope lock. For a kind
requiring a promotion, missing workflow, snapshot, digest or receipt bindings
give the broker's `PROMOTION_RECEIPT_INVALID` refusal. Terminal replay keeps
the recorded outcome. Historic migrations cannot populate the live revisions.

### Fresh ALLOW reservations

Install `allow_reservation.sql` after the key, acceptance-policy and sealed
receipt routines. The deployment's trusted policy publisher holds an
`ActivePolicy` shared guard across `PostgresLedger::publish_current_authorization`.
It compares the loaded D-006 digest with the separately expected bundle and
records its revision under the current ownership fence and its dedicated
SQL login. An absent or rejected trusted policy can withdraw authorization.
Only the scope's configured `authorization_custodian` can publish. Ordinary
workers receive the reserve function and the two scoped read functions.
Creating another process-local policy cache cannot change the coordinated
authorization head.

The real broker produces a grantless `ReserveRequest` only for a fresh
kernel ALLOW. PostgreSQL rechecks the seal, the current authorization bundle
and current acceptance policy inside the reservation transaction. The action
may name an admitted workflow. A promotion-dependent effect must match the
current workflow, promoted artifact, both policy digests and the durable
promotion receipt at reservation and dispatch. With the tenant quota locked,
the transaction claims the idempotency key, charges one outstanding receipt and appends an event tied to the live
policy revisions, seal identity, SQL principal and fence. A concurrent exact
retry resumes the existing reservation without a second charge. After
reauthorization a matching reservation retains its identity and records the
new revision. A migrated reserved receipt lacks the live creation event and
cannot be resumed by this operation.

An accepted reservation has no permit. Grant-backed ordinary requests follow
the M4 route below. Installed admission and independent multi-worker
qualification remain open.

### PostgreSQL workflow worker

The coordinator schema package includes `workflow_authority.sql`. The
installation order and separate login privileges are exercised in
[the disposable deployment](tests/run-disposable.sh). The policy custodian
publishes the current workflow protections. An authenticated M3 operator
creates the initial workflow or updates its immutable artifact through the
broker and a separate workflow custodian. Each commit records the scoped
revision and provenance in PostgreSQL.

A host can construct one long-lived `PostgresWorker` per controlled target
from the admitted ledger and sink at the same scope and epoch, the active
policy, trusted clock, current keys and ingress bindings. Its `execute`
method takes a request, its keyed ingress seal and an optional grant label.
The broker reads the workflow revision from PostgreSQL. Reservation and
dispatch check it again under the database fence. An exact retry cannot
rebind a pending receipt to a later revision. The sink bridge and observer
retain their separate credentials and reconciliation duties.

For an existing coordinator, install `workflow_authority.sql` and reapply
`m4_grant_use.sql` with the schema owner. The upgrade withdraws direct
worker grants on the old fingerprint-only ALLOW routines. Configure the
current worker login for `read_workflow`, `reserve_sealed_allow`,
`dispatch_sealed_allow` and the revision-taking `use_m4_grant` overload.
Grant `bind_workflow_protection` to the authorization custodian. Republish
the current policy using its original expected predecessor to bind its
protection rules. Grant `administer_workflow` only to the scoped workflow
custodian behind the authenticated administration service. The worker login
belongs to the trusted seal-verifying broker process. End users submit sealed
requests to that process. Initial creation rejects both protected states and
the target of any protected edge. An artifact update retains the state and
advances the revision.

A worker provisioned with `with_promotion_sources` accepts a sealed
`workflow.transition` through `promote`. Its owner supplies the acceptance
record and attestation sources, immutable snapshot store, scoped evidence
catalog and current signed acceptance selection. D-052 publication uses a
separate authenticated evaluator publisher. Its exact intent is recoverable
through `evaluator_publication_revision` after an uncertain commit.

For a protected edge the fenced transaction checks the workflow revision, both policies,
registered evaluators, evidence freshness, signing keys and prior use. It
advances the workflow, consumes the record and attestations, and records the
receipt and ordered security audit together. An exact retry verifies the
current ingress key and recovers the committed receipt. The sealed effect
paths check the bound receipt, artifact, workflow and policy again before use.

An unprotected edge uses the same provisioned promotion worker and sealed
`promote` entry point. The broker classifies the edge under its held
authorization policy. PostgreSQL rechecks the exact published bundle and
classification, source state, expected revision, ingress key and epoch. The
transaction retains the artifact and last protected acceptance, records the
new ordinary receipt and security audit, and spends an effective M4 grant
against that receipt. The broker rechecks trusted time and the request
deadline before commit. Ordinary receipts carry no acceptance proof.
Downstream effects requiring promotion bind to the retained protected
receipt for the current artifact, state and policies.

Provisioning assigns the promotion writer only to the existing seal-verifying
broker, and evaluator publication and its recovery read only to the admitted
D-052 publisher. For an ordinary human criterion, the worker's `request_signoff`
stores the parties and deadline of the verified source request. The M4 channel
binds the displayed workflow, record, criterion, artifact, policy, expiry and
exclusions to a fresh passkey challenge. The scoped `signoff_authority`
assignment, current credential, enrollment and separation checks govern
signing. Promotion rechecks them under the fence, consumes the signed criterion
with its receipt, and retains the signing ceremony and audit reference for replay.
For a governed source, submit both original signatures and the complete host
envelope through `request_delegated_signoff`. Configure the broker with
`with_session_source` and the M4 process with `with_signoff_sources`. Its
deployment-owned `SessionSource::signoff_witnesses` implementation returns
every source envelope and its original signatures for each requested signoff,
and holds each authenticated service connection and current issuer head through
the transaction. The signer sees the complete ordered lineages and excluded
requesters and agents. The ledger checks the exact source set at display,
challenge issuance, signature verification and promotion. Scope the M4 login's
EXECUTE privileges to `session_prefix` and `session_signing_key` for these
checks. An exact retry of a committed signing assertion can use historical
source envelopes and signatures after their service connections close.
The standalone approval listener has no deployment-specific source
provider. Governed-source signoffs require a channel instance configured with
the service integration.

The delegated transition requires the independently fenced M5b session issuer.
Quorum also requires a scoped signed selection and complete attempt owner.
The scoped integration exercise uses disposable evidence. Governed deployment,
independent multi-worker qualification, and M5 and release gates remain open.

#### In-place promotion schema update

For a coordinator already at the `c0f9e1c` schema, the schema owner applies the
following files in order, with `psql -v ON_ERROR_STOP=1` on the coordinator
database. A fresh installation applies the same update after
`security_owner_audit.sql`.

1. `protected_promotion.sql` installs the evaluator and promotion facts, their
   role bindings and private transaction routines.
2. `m4_grant_lineage.sql` extends ordinary M4 single-use tracking to promotion receipts.
3. `promotion_bindings.sql` replaces the sealed effect entry points and the
   enterprise audit view in place, then installs the audit triggers. Existing
   grants on the sealed entry points and existing audit identities are
   preserved. A promotion or publication without its audit anchor rolls back.
4. `ordinary_transition.sql` installs unprotected transition receipts, their
   readback checks and the separate broker entry point.
5. Reapply `m4_grant_use.sql` to install the current M4 grant-use routines.

For an existing coordinator at `a54a218f`, apply `m4_read_session.sql`,
`delegated_promotion.sql`, `delegated_approval.sql`, `human_signoff.sql` and `quorum_promotion.sql`
in that order. These migrations create private tables and functions. Grant
   `record_signoff_source`, `signoff_context`, `signoff_sources_fresh` and `promotion_signoff` to the
   seal-verifying broker. Grant `signoff_context`, `signoff_issue`,
   `signoff_read`, `signoff_commit` and `signoff_refuse` to the configured
   M4 process. Each role still requires its scoped admission.

From the `bc8fbab` schema, reapply the current `promotion_bindings.sql` and
then apply `ordinary_transition.sql` once. The schema update preserves the
original receipt and workflow row shapes used by protected audit commitments.
Provision EXECUTE on
`writ_ledger.commit_ordinary_transition(text,text,text,text,bigint,text,text,text,text,text,text,text,text)`
only for the admitted seal-verifying broker with a matching scoped
`promotion_broker` assignment.

The update creates empty role-binding tables. Installation and subsequent
provisioning of the existing broker and publisher logins are separate. The
disposable installer checks that a previous worker retains its sealed entry
point, receives no protected commit or internal helper privileges, and that
the original historical audit bytes still match.

### D-066 ordinary M4 grant authority

The scope’s trusted M4 process connects with its dedicated TLS/SCRAM login
and fixes its approval channel and effective clock once. The configured
channel uses the same M4 WebAuthn verifier, challenge checks, reviewer
separation, decision and grant constructor as SQLite. Its callers submit
the displayed request, approve/deny intent, idempotency identity and raw
assertion response. The ledger compares the exact canonical displayed
context to the stored ordinary pending request and its audited creation.
A decision targets one explicitly admitted ordinary ingress realm per scope.
Delegated approvals and stopped-recovery requests retain their own authority
prerequisites. An ordinary grant-backed protected transition checks the exact
approved action, current grant, signed evidence and workflow in one transaction.
It spends the grant against the promotion receipt without reserving an effect
slot or issuing a permit. A failed evidence check leaves the grant available.
Recovery requires the original grant-use row alongside the consumed evidence.

Under the scope fence the ledger selects the enrolled human, complete linked
identities, current scoped approver assignment and active passkeys. It binds
RP, origin, channel, subject, allowed credentials, intent, idempotency key,
request fingerprint, issue time and expiry to a private challenge. M4
re-verifies user verification, credential, method and digest against that
challenge. The transaction records any credential update, consumes the
challenge, closes the pending request, links its audit event and persists
the decision. Only an approved decision supplies the single-use, 600-second
grant and canonical binding. Identical committed retries recover the durable
result after reauthentication. Terminal refusals burn an identified issued
challenge; verifier unavailability leaves it eligible until expiry. A failed
commit returns storage uncertainty. A subsequent attempt re-reads durable
state before deciding.

The broker's reserve, dispatch and protected promotion paths share the scoped
`current_m4_grant` lookup. It joins the consumed challenge and decision, reviewed
request, approval event, subject, credential and original role assignment.
It compares the original displayed action with the sealed request, rechecks
the channel profile, and checks both the grant and the principal's current
authority. M4 revocation uses a separately challenge-bound intent on the same
channel. A scoped revoker can revoke a grant in its scope; its approver can
revoke their own unused grant. Withdrawal of a subject, credential or role
requires an explicitly designated global M4 revoker. The identity fence
serializes those withdrawals against grant issuance and use across scopes.
The audit retains the consumed challenge, identity and the grant's use state
when revoked. Ordinary runtime receives only the grant-use entry.
All M4 tables and constructor routines are private
by default. M4 function privileges, including the commit routine, belong
exclusively to the trusted ceremony process. Their credential has the same
sensitivity as direct access to the SQLite M4 ledger. Keep it isolated from
broker workers, OIDC verifiers, effects, migration callers and agents.

The disposable harness installs `m4_ceremony.sql`, `m4_grant_use.sql` and
`m4_revocation.sql`. After protected promotion is installed,
`m4_grant_lineage.sql` binds each grant use to its execution or promotion
receipt and preserves existing execution references during upgrade.
They create no authorized identity. Production requires an admitted M4
channel/login, verified passkey enrollment and complete identity links,
attributable scoped roles, distinct runtime and effect custody, and tested
withdrawal, custody, reconciliation and cutover under the designated
deployment's failure and recovery conditions. OIDC assurance and archived
SQLite grants retain their existing semantics. Neither can issue a positive
grant through this route.

### Authenticated approval reads

Install `m4_read_session.sql` after `m4_revocation.sql` and before `human_signoff.sql`. The upgrade checks existing approval and revocation challenge IDs and verifier-state digests for collisions in one transaction. A collision aborts the upgrade for review. The installer grants no role. Give the private M4 login the read-session routines listed at the end of the migration alongside its existing M4 routines. Keep the internal trigger function and all direct table access private.

A login binds the configured relying party and channel, a server-held page identity, an enrolled subject, allowed credentials and the current epoch. Finishing the passkey assertion consumes the challenge and records the read session in one transaction. An identical authenticated retry returns the original audit sequence and expiry. Each protected read checks that durable record, the live subject and credential, the absolute 15-minute lifetime and the permission for the requested target. The scoped inbox returns at most 50 pending requests per page. Decisions, signoffs and revocations each require their own displayed context and fresh assertion.

### Serve the PostgreSQL approval channel

Build the isolated listener with
`cargo build --locked --release --manifest-path m10/approval-listener/Cargo.toml`.
It links the existing WebAuthn verifier and loopback HTTP approval page to the
PostgreSQL M4 authority. Its separate lock uses registry packages from the
root and PostgreSQL locks, including the root's reviewed `serde_with` patch.
Native TLS inventory, the combined graph's release review and deployment
custody remain deployment prerequisites.

The service manager starts `writ-postgres-approval-listener` with a private
UTF-8 JSON object on standard input and closes the input stream. Keep the
profile and the runtime login in the M4 service's credential realm. All 15
fields are required. The exact tenant, project, source, stage and epoch select
the scope. Database host, port, database name, dedicated SQL login, password
and CA certificate select its verified TLS/SCRAM connection.

```json
{
  "contract": "writ-postgres-approval-channel/1",
  "listener_port": 8443,
  "subject_issuer": "writ-local",
  "channel": "approval-listener",
  "tenant": "<admitted tenant>",
  "project": "<admitted project>",
  "source": "<source rows SHA-256>",
  "stage": "<staged inventory SHA-256>",
  "epoch": 1,
  "database_host": "<PostgreSQL TLS hostname>",
  "database_port": 5432,
  "database": "<database>",
  "login": "<designated M4 login>",
  "password": "<service credential>",
  "ca_pem": "<PEM certificate, including its newlines>"
}
```

The process verifies the fence, the trusted clock and the database channel
profile before binding `127.0.0.1:<listener_port>`. The profile fixes RP id
`localhost` and origin `http://localhost:<listener_port>`. SIGTERM and SIGINT
stop new work and drain in-flight requests using the J-8 deadline. The M4
login needs the scoped floor and M4 entry points, including
`m4_read_session.sql` and the criterion signoff routines where supported.
Use the explicit grant list in `tests/run-disposable.sh` when provisioning
the corresponding reviewed profile. The listener's supported page operations
are sign-in, inbox, approve, deny, criterion signoff and revocation. Identity
provisioning stays with the admitted custodian.

For disposable browser verification, set `WRIT_M10_TEST_APPROVAL_LISTENER`
to the built executable and `WRIT_M10_TEST_CHROMIUM` to a headless-capable
Chromium executable before running the PostgreSQL harness. The fixture
provisions an isolated scope, a virtual authenticator and a pending request,
then exercises the installed listener and reads back the committed PostgreSQL
challenge, audit, grant and withdrawal. Virtual UV is engineering evidence.
Designated host and real-authenticator qualification retain their own gates.

### Close and verify a scoped broker audit range

Install `audit_segments.sql` after the failure and approval writers. The
deployment authority can grant EXECUTE on `close_audit_segment` and
`read_audit_segment` to the designated audit custodian. Both operations also
require a matching per-project entry in `audit_segment_custodian`, an
admitted SQL login, the current inventory digests and the ownership fence.

Call the close routine in READ COMMITTED with tenant, project, source and
staged digests, epoch, previous end sequence and previous digest. Start at
sequence zero with 32 zero bytes. Retain the returned receipt independently.
Each call closes up to 256 original audit rows. It holds the same project
lock that writers acquire before allocating an event sequence. A retry from
the same predecessor recomputes the stored range, including the immutable
failure and approval creation details, and returns the original receipt.
An empty next range returns SQL NULL.

The read routine takes the same admission binding, previous end sequence and
the expected **closed** digest. It checks the range again and returns the
ordered sequence and exact UTF-8 event bytes. Start verification with
SHA-256 of the previous digest concatenated with PostgreSQL's UTF-8
`json_build_array` text for the contract `writ-pg-audit/1`, tenant, project,
previous end sequence, recorded source and staged digests, closed epoch and
closing login. For each row in ascending sequence, hash the running digest
concatenated with SHA-256 of its payload. Compare the final digest, end
sequence and count to the separately retained receipt.

The latest database observation time is unknown for any segment containing a
row from before the timestamp migration. The receipt covers the broker
`audit_event` stream. Other owners' streams, independent anchors, trusted
expiry time, legal holds, signing and governed retention have separate
integration requirements. Neither SQL routine removes history.


### Bind an adapter observation to its original dispatch

The broker carries the permit number returned by T-dispatch through the
adapter result to T-observe. Both the SQLite and PostgreSQL ledger updates
condition the terminal transition on that exact permit. The PostgreSQL scoped
observer commits the event and releases the tenant charge in the same
transaction. The observation upgrade replaces the existing function body,
preserving its identity, existing grants and grantor chains. Bare status
values from older clients are refused. The Rust driver supplies the status
and permit as separately typed bind parameters for the versioned outcome.

The disposable PostgreSQL test submits a wrong permit before two matching
workers compete, checks a single commit, and reads back the permit, terminal
event and released charge after restart. The SQLite adapter test substitutes
the receipt permit after the independent effect commit and confirms that the
ledger preserves the pending observation. New enterprise dispatch still
requires a qualified effect target with cross-process fencing; these checks
exercise observation of an existing dispatch.


### Preserve controlled adapter outcomes across permit renumbering

For a source that used the local M3 controlled adapter, stop that owner and
run `python3 -B m10/postgres/controlled_history.py PATH_TO_EFFECT_DB` as its OS
owner. Retain the reported SHA-256 and ledger ID independently. The reader
takes the controlled store's canonical owner lock, verifies the exact
`writ-effects-2` schema and its ledger identity, and reads committed WAL.
Each applied permit must have one independent effect row with identical
tenant, idempotency key and request fingerprint. A consumed failed permit
must have zero effect rows. An orphaned or inconsistent effect refuses the
whole conversion.

Add `--controlled-effects PATH_TO_EFFECT_DB --expected-controlled-effects SHA256`
to the receipt conversion with its required target-accounting and assignment
pins. The version 4 projection contains a `staged_controlled_effect` COPY
stream. In the verified PostgreSQL staging transaction every record must
join its original ledger, source permit, tenant, key and fingerprint to an
original receipt and its assigned project and target permit. The stream
retains the result and the original applied effect sequence. An incompatible
terminal receipt, absent mapping, duplicate permit or changed source
aborts publication. The ordinary receipt and tenant charge streams retain
their source state, including outstanding uncertainty. The v7 source stage also
retains the three delegation authority, scope and event tables and verifies
each returned COPY stream. These remain historical records. A missing controlled
record provides no outcome. Filesystem and runner effects retain their own
observation procedures. Installing recovered outcomes on an admitted target
still requires the governed migration and effect coordination.

For a historical human revocation export, supply `--include-revocations` to
the same pinned converter. Version 5 includes the approval streams and
`staged_revocation`. The source target, scoped use state, committed time and
reason are joined to the consumed challenge, actor credential, ceremony
channel, original audit and ledger ordering rows. The projection covers
ordinary revocation ceremonies and administrative role withdrawal. Subject
and role revocation markers must match their original time. Credential
revocation requires its stored revoked status. A missing source or conflicting
scope aborts the export. These records carry no current enterprise authority.

### Enterprise review and transactional effect sink

After the ordinary approval window, install `enterprise_identity.sql` and
`enterprise_review.sql` on the coordinator. The deployment authority supplies
each scope's exact issuer, audience, MFA classification and freshness policy,
plus separate registrar and verifier identities. The registrar can enroll a
single scoped approver credential, bind its complete set of requester/agent
links, or permanently withdraw that enrollment. An empty, explicitly
registered link set is distinct from missing enrollment evidence. Changing
the set requires withdrawal and a new enrollment.

The provider verifies its code exchange and signature independently, then
records challenge-bound authentication evidence. The scope, admission, epoch,
enrollment, nonce, issuing configuration, intent, request context and trusted
time must agree. The review read checks the recorded credential and its
links against the actual requester and agent again, including after
revocation. The result is input to the broker decision ceremony. A current
infrastructure login, a staged historical audit row or a receipt of successful
MFA cannot create an executable M4 grant. The isolated verifier candidate
and its outstanding dependency review are described in the OIDC review.
[Verifier review](../oidc-review/README.md)

Install `sink_takeover.sql` and `sink_dispatch.sql` on the coordinator after
the enterprise accounting schema. Install `effect_sink.sql` on the separately
controlled transactional target. Both installations start with empty admission
tables. Each live scope needs its pinned inventories, independent sink
identity, separate coordinator and drain identities, and an explicitly bound
adapter login for each epoch. A successor cannot reuse its predecessor’s
adapter login. The adapter remains responsible for verifying J-3 before
claiming its permit.

A real receipt transition captures the issuing epoch in the coordinator.
The independent bridge reads that exact permit and registers it at the sink.
The epoch-specific worker can claim it once. Uncertain delivery leaves the
claim discoverable and blocks completion of the drain. Settle it only in the
actual effect transaction or from independently durable outcome evidence.
Requesting the drain blocks new coordinator dispatches. The sink closes old
claims, waits for pending settlements and persists a UUID and digest of the
ordered outcomes. The separately admitted sink acknowledges only its durable
receipt. The existing accounted takeover checks it before changing epoch.
Fresh connections can read the matching committed successor and activate
its separately provisioned adapter. Historical dispatches have no inferred
issuing epoch. Choosing the real deployment sink, authenticating its bridge
and fencing every effect owner and worker remain deployment requirements.

For an existing grantless ALLOW reservation, install `allow_dispatch.sql`
after the ALLOW reservation and sink schemas. The caller supplies a broker
`Authorized` value while holding its shared policy guard.
`PostgresLedger::dispatch_reserved_allow` authenticates the ingress key,
checks the current independent sink enrollment, and requires the live
authorization and acceptance revisions under which this exact request was
reserved. The transaction allocates one permit, changes the receipt and
commits the original epoch binding for the independent sink. A lost reply
can be discovered from a new connection. Repeating dispatch cannot
allocate or present another permit. An approval-required action refuses at
this entry. A numeric receipt alone cannot authorize an external effect.

The ordinary broker `execute` entry now uses the same grantless dispatch
transaction. Its sealed intent carries the guarded effect context into
PostgreSQL. `PostgresEffectAdapter` runs the broker's J-3 verification
inside the sink transaction and checks the exact tenant, project and permit.
Its notification sends only the key and fingerprint to the independently
authenticated `DispatchBridge`. That bridge reads the permit from the
committed source dispatch and registers it only at the matching sink.
The adapter claims the registration before invoking the separately installed
`writ_effect_target.apply(bigint,jsonb)` function with the permit number
and the verified request. This profile supports target writes in the local
PostgreSQL transaction. A true result commits the write with its consumed
permit and outcome. A false result rolls the target savepoint back and
records a consumed failure. A database error rolls back the outer transaction.
An unavailable commit acknowledgement leaves the coordinator dispatch
charged until an authorized observer reconciles the adapter's durable outcome.

The disposable fixture races two Rust brokers on one sealed request. They
use separate coordinator and sink connections. Their single J-3 permit
produces one committed target write. A second request exercises a target
that partially writes and then returns false. Its partial write disappears
while its failed outcome survives. The worker lacks observation rights.
An independently logged-in observer reads the exact applied and failed
evidence through the broker and recovers both receipts. Deployment still
has to designate the effect owner, independently authenticated bridge and
observer, actual transactional target and successor identities. The
fixture calls the bridge in-process with separate logins for this exercise.


The PostgreSQL 17.12 disposable case used a J-3 sealed request, a kernel
ALLOW decision and the normal broker reservation. A fresh TLS connection
read the dispatched fingerprint and original permit. Replay, a withdrawn
policy, and an approval-required action refused dispatch. The independent
target campaign separately exercised generated multi-worker groups against
distinct coordinator and sink databases. It recovered the outcomes after
an actual client connection loss and compared each resource with a
serialization of the individual accepted operations. Mutations weakening
request identity, single-use claims, unresolved-drain handling, epoch login
isolation or terminal outcomes each failed its associated property.

The session authority starts empty. Its installation binds the original ledger,
tenant, project, issuer, realm, generation, two distinct ingress keys and
the initial M5b history digest. Give `session_prefix` and `session_signing_key` to the scoped lifecycle
verifier, promotion broker and M4 reviewer. Give `append_session_head` to
the lifecycle verifier only. The M4 login also needs `session_approval_display` and
`session_approval_context`, and the promotion broker needs `record_session_approval`.
The issuer verifier compares each signed successor with the complete scoped
event prefix. A configured `SessionSource` pins the authenticated service
connection and independently current head through each use. For an approval
edge, `request_delegated_approval` produces the frozen human display, and the
M4 channel verifies the same envelope and both signatures during the human
ceremony. Install the independent M5b review source with `with_session_reviews`.
It supplies the original signed request by ID and pins its authenticated
connection and independently current issuer head until transaction commit.
Delegated reviews require this installation input. Promotion compares current signer enrollment, linked identities
and every member with the original policy, grant and envelope under the spend
fence. The ordinary grant channel retains its original authority.

The quorum upgrade retains the existing promotion broker ACL. Its empty `quorum_selection`
table admits no high-stakes policy on installation. Each row pins the closed
eligible evaluator to independence-group map of one criterion under its
verified policy digest and scope. The trusted policy guard and the complete
attempt source remain required. The receipt records the signed envelope
digest and every contributor's identity, digest and verdict under the
existing owner audit. PostgreSQL checks current signed evaluator publications,
key material, threshold and the exact pass set in the promotion transaction.
D-061's live trust, independence review and deployment gates remain open.

### Coordinated native recovery of a dedicated PostgreSQL and Neo4j cohort

`native_recovery.py` uses a dedicated single-scope PostgreSQL ledger,
its separately controlled transactional sink and an offline Neo4j user
database. The named libpq services must authenticate the deployment's backup
operators. They need native backup privileges and permission to take a
table SHARE lock in the configured schemas. The Neo4j operator must own
the stopped database and its transaction logs. Keep the explicit graph
configuration, private encrypted scratch, separate recipient certificate
and separately held unwrap credential with their respective owners.

Use `writ-native-pg-neo4j-recovery/2` for new profiles. Pin the exact
private JSON profile bytes independently. Fields `generation` and
`max_bytes` are positive integers; `recipient_sha256` binds the exact PEM
certificate. The `ledger` and `sink` fields are the respective
`identity(service, role, include_oid=True)` arrays in the operator. They bind the database
name and PostgreSQL system identifier, tenant, project, source/staged
migration digests, current epoch, respective first admitted epoch or sink ID,
and the database OID. The first admission survives writer takeover. Restore
verification checks the cluster identifier and OID of each source and target,
including after a database rename. Existing version 1 profiles still bind
the original databases by cluster identifier and name. Their source identity
check requires the original names to be retained.
Version 2 also pins `ledger_schema_sha256` and `sink_schema_sha256` from
`pg_schema_commitment(service, role)`. Use the same reviewed PostgreSQL
client and server versions for capture and verification. These pins cover
the native schema dump, including schema owners, routines and object grants.
Role memberships and deployment identity still require the restore owner.
`ledger_rows_sha256` and `sink_rows_sha256` are the independent
`pg_commitment(service, role)` results over their governed schema tables.
`graph_name`, `graph_transaction` and `graph_store_sha256` bind the native
database name, last committed transaction and `store_commitment(database_path)`
over the stopped record and index files. The transient database lock has
no payload. Use the deployed continuity owner to retain the current inputs
and the resulting ciphertext commitment.

The capture command takes `--profile`, `--profile-sha256`, `--scratch`,
`--recipient`, `--destination`, `--ledger-service`, `--sink-service`,
`--neo4j-admin`, `--graph-data` and `--graph-transactions`. It takes both
PostgreSQL freezes without waiting for writers, exports their snapshots,
checks the durable independent permit and receipt bindings, and runs native
pg_dump with original role/ACL metadata. While both freezes remain held,
the graph owner must pass native offline info, dump and independent file
checks. The archive publishes the three native dumps encrypted to the
pinned CMS recipient; no original store is modified.

Use the `stage` command with the same profile, scratch and recipient, plus
`--archive`, independently retained `--archive-sha256`, `--key` and a
private `--destination`. It authenticates the envelope and produces native
dumps suitable for separate, empty restore targets. Use native pg_restore
with its original ACLs and pre-provisioned roles, and neo4j-admin database
load into a stopped isolated database; a new system database and credential
store are the deployment owner's responsibility. The `verify-restored`
command takes the same scope and store arguments as capture, omitting the
recipient and destination. It checks separate restored PostgreSQL identities,
complete governed table data including audit/order, both effect mappings,
and the actual restored graph transaction and files before operator review.

Run the conventional drill from the source root with
`WRIT_M10_TEST_PGBIN`, `WRIT_TEST_NEO4J_ADMIN` and `JAVA_HOME` pointing
to the approved native tools. Run
`python3 -B m10/postgres/tests/native_recovery_drill.py`. It creates its
own peer-authenticated PostgreSQL cluster and native graph. The December 8
run recovered permit 1, the original terminal receipt and sink fingerprint,
and the scoped native graph's two related nodes. A changed sink outcome on
the isolated restored target refused verification. With zero intervening
writes, capture start to simulated loss measured 12,885.73 ms. Loss to
independent native restore, consistency check and semantic verification
measured 19,797.60 ms. These are observations of one disposable cut, with
the original deployment-wide RPO, RTO, service SLO, independent audit pins,
protected restore and accountable operating exercises outstanding.

The final phase of `tests/run-disposable.sh` takes a SHA-256-manifest
physical base backup of the completed PostgreSQL fixture. A missing
`pg_control` prevents both verification and startup. With the intact image
it starts a second server, streams WAL and commits a current worker's audit
event with synchronous remote apply. Immediate loss of the original
postmaster interrupts a separate open TLS transaction. After standby
promotion the committed event survives and the interrupted mutation is
absent. The old endpoint stays offline, a stale epoch cannot append, and
a new authenticated worker at the current epoch commits normally.

The two governed fixture databases share this physical replication group.
The promoted adapter recovers the original successful and failed outcomes
with their exact permits and fingerprints and refuses both repeat claims.
Readback checks one actual target mutation, the recorded quotas and a
separate unresolved receipt. The PG17.12 exercise measured 372.85 ms from
starting the primary shutdown to the checked successor. Deployment routing,
independent failure domains, production interlocks and approved recovery
objectives require the actual operators and topology.
