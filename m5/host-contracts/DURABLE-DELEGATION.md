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
with an independent lifecycle key. `writ-delegated-action/2` wraps the complete
ActionRequest, issuer binding, leaf generation and ordered `members` array
under the host ingress key. Each member supplies its principal, agent, session
ID and generation, and exact parent. The relying transaction compares every
presented member to its freshly reconstructed ledger chain.
`writ-delegated-request/1` binds its fingerprint and the canonical member chain
under the lifecycle key. Extracting the nested request invalidates the host
seal. Bare J-3 requests continue to exclude authoritative agent and parent
identities under J-6.

The SQLite separation lookup reads the admitted mapping and matches it to the
ledger ID and separately current head. It verifies both keys and their
revocations, replays every active member including each parent generation, and
reads current human enrollment and linked identities in the relying transaction.
It returns the leaf and a scope-, generation- and issuer-bound digest for
exact grant matching. The M4 challenge verifies the configured human assertion
and freezes the whole request fingerprint, lineage and kernel decision. Grant
reservation and dispatch each verify the exact grant, presenter and current
issuer journal inside the owning transaction.

The focused regression uses independently keyed synthetic identities. It covers
v6 migration with historical records, refusal before issuer admission, a real
owner's append and exact replay after restart, individual ancestor and leaf
exclusions, revocation, request substitution and parent reissue.

```sh
cargo test --offline --locked -p writ-ledger-sqlite --test delegation_authority
```

The broker stores each contributing transition envelope's fingerprint against
the signoffs named in its verified acceptance record. The human display and
challenge bind `writ-signoff-lineages/1`, whose `sources` map is keyed by
complete envelope fingerprint. Each `writ-signoff-source/1` entry binds
the ordered approval lineage and the digest of both signatures. A current,
distinct proof is required for each governed source at issue, signing and
promotion. All ancestor and leaf identities participate in signer separation.
Promotion verifies the presenter and frozen evidence before atomically
consuming the signoffs and record. An identical, authenticated terminal
ceremony retry returns the original result after a contributor closes.

The verified service composes these operations on one reconciled launcher
broker. Historical G4 approvals and signoffs retain `unavailable`. A
provisioned realm refuses separation-dependent use of these contexts.
Historical pre-admission receipts retain their replay semantics.

Installed integration requires qualified M5a-05, verified M5b-03 and J-2/J-8
disposition, a provisioned independent issuer, its current fenced head, and
reviewed host and human transport. Independent M5b-11 proof and boundary
review and installed observations remain open.
