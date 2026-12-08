# Scoped SQLite lifecycle journal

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

## Owner-fenced lifecycle writes

The local ledger v7 stores the session events, current scoped revision and
admitted lifecycle authority together. Exact v6 opens for existing operations.
The explicit upgrade keeps existing M4 decisions, grants and history. It creates
empty lifecycle tables. Creation and upgrade confer no writer authority.

The service's in-process writer requires a verified deployment and the matching
configured adapter, tenant, project, ledger and host ingress key. It takes time
from the service clock and keys from the service registry. The owning ledger
checks its epoch, registered and unrevoked issuer key, issuer generation, realm,
current history and issuer-signed successor head. One transaction appends the
event and advances the authority head. The exact latest update can replay after
a restart. For an older revision the caller must reconcile the retained history.

`writ-session-history/1` binds the initial ledger, issuer, realm, scope and
issuer generation. `writ-session-event/1` binds the previous digest and exact
next event. `writ-session-head/1` attests the resulting digest and revision
with an independent lifecycle key. `writ-delegated-action/1` wraps the complete
ActionRequest and exact session generation under the host ingress key.
`writ-delegated-request/1` binds its fingerprint and the canonical member chain
under the lifecycle key. Extracting the nested request invalidates the host
seal. Bare J-3 requests continue to exclude authoritative agent and parent
identities under J-6.

The SQLite separation lookup reads the admitted mapping and matches it to the
ledger ID and separately current head. It verifies both keys and their
revocations, replays every active member including each parent generation, and
reads current human enrollment and linked identities in the relying transaction.
It returns the leaf and a scope-, generation- and issuer-bound digest for
exact grant matching. Application code must verify the human ceremony and
consume this binding inside the same committing transaction.

The focused regression uses independently keyed synthetic identities. It covers
v6 migration with historical records, refusal before issuer admission, a real
owner's append and exact replay after restart, individual ancestor and leaf
exclusions, revocation, request substitution and parent reissue.

```sh
cargo test --offline --locked -p writ-ledger-sqlite --test delegation_authority
```

The installed writer and externally current issuer head need the verified
M5b-03 and M5a-05 inputs and proof review. Production M4 contexts currently record `unavailable`. Once an issuer realm
is provisioned, the M4 ceremony and protected promotion transactions refuse
those historical contexts for that realm. Reservation and dispatch both
check the presenting realm and project from the sealed request, even when
the agent and parent labels are absent. A held grant use remains recorded
if admission occurs between reserve and dispatch. Terminal receipts retain
their original replay behavior. The broker still needs to carry the
versioned delegated request and lineage binding into its own use-time decisions,
approval and signoff contexts, grant reservation and dispatch, and promotion.
The service writer introduces no host or admin socket operation.
