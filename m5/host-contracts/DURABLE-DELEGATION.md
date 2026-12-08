# Scoped SQLite lifecycle candidate

The isolated store commits an append-only event and its scope high-water mark
in the same immediate SQLite transaction. It requires an exact expected
revision, validates existing lineage and the proposed transition under that
transaction, and limits each scope to 4,096 lifetime events. A reader loads
the mark and ordered events together, then validates the complete prefix
before exposing a borrowed view. A stale generation cannot replace an
ancestor. A failed commit must be reconciled against the scoped log before
another write attempt.

An admitted writer can stage a transition with `append_in_transaction` inside
its own SQLite workflow transaction. The store verifies the complete history,
new event and revision under a savepoint. The enclosing commit can publish
its workflow facts and the lifecycle event atomically. After a refused event,
the savepoint rolls back its partial writes. The service must still bind the
writer, scope, proof and facts at the protected entry point.

The isolated migration entry point accepts an ordered, caller-verified scope
history. Replay validates the source high-water mark and every generation
before writing. The destination imports the whole history and high-water mark
in one transaction. Exact-prefix readback recognizes retries even when the
destination has advanced. An existing incomplete or conflicting history
requires explicit reconciliation. For recovery from an authenticated SQLite
backup, `recover_scope` checks the pinned source revision and reads the full
scoped history in one read transaction. It releases the source before writing
the destination and applies the same validated import and retry rules.

Run the store boundary under the approved offline Cargo and pinned SQLite
environment. Use a fresh target directory to keep the selected rusqlite
artifact unambiguous.

```sh
store_target=$(mktemp -d)
cargo build --locked --offline --target-dir "$store_target" -p writ-kernel -p writ-ledger-sqlite
set -- "$store_target"/debug/deps/librusqlite-*.rlib
test "$#" -eq 1
test -f "$1"
rustc --edition 2021 -D warnings --test m5/host-contracts/delegation_store_boundary.rs \
  -L "dependency=$store_target/debug/deps" -L "native=$SQLITE3_LIB_DIR" \
  --extern "writ_kernel=$store_target/debug/libwrit_kernel.rlib" \
  --extern "rusqlite=$1" -o "$store_target/delegation-store-tests"
"$store_target/delegation-store-tests"
```

The candidate takes a caller-owned SQLite connection on disposable stores.
Production adoption needs a reviewed choice of ledger placement and migration,
the service ownership and durability settings, authenticated lifecycle
writers, and use-time binding in the request proof, grants, approvals and
transitions.
