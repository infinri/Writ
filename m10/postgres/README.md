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
admission contract. The Rust adapter, broker quota and permit transactions,
receipt reconciliation and governed tenant isolation remain open.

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
