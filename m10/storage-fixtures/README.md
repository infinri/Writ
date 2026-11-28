# M10 enterprise storage transition fixtures

The typed Python interface is `writ-ledger-transition-fixture/1`.

D-051 permits isolated transaction and concurrency fixtures. This pure model consumes the semantics of the reviewed `LedgerStore`, `GrantLedger`, `ExecuteLedger`, and `TxFailure` contracts from `broker/src/store.rs`, with in-memory state as an explicit double. The model covers a single exact scope and one single-use grant, atomic reservation, idempotency conflicts, fenced ownership changes, durable dispatch intent, and unknown commit outcomes. [Broker storage contracts](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/broker/src/store.rs) · [Enterprise acceptance constraints](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/security/ENTERPRISE-READINESS.md#postgresql-acceptance-constraints)

Run from the workspace root.

```sh
python3 -B -m unittest discover -s m10/storage-fixtures -v
```

Both lost-commit branches have the same caller outcome. Tests may inspect the fixture state to assert which branch was simulated. A dispatch intent blocks reuse in the committed branch, and recording completion requires the fixture observer's exact matching record. The model has no worker, real authorization, effect API, database connection, or automatic recovery loop. Its ordered requests model the two serializations of competing reservations. Production acceptance still requires a PostgreSQL isolation and fencing design and live failure, load, migration and tenant-isolation campaigns with independent effect observations.
