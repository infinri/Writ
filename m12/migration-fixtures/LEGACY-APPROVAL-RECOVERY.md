# Legacy approval-label recovery design

CO-M4X-04 remains subject to review and disposable migration qualification.

Under M4, a pre-M4 row with label `approval/<request-id>` can occupy the
label for a new human approval. The insert fails with `GRANT_REF_IN_USE`,
the challenge reaches a terminal refusal, and the request remains pending
until expiry. The O-14 marker keeps the old grant non-executable. An
identical action under the same policy can generate the same request ID
again because the ID binds the action and policy and has no nonce.
Waiting for expiry addresses the request's lifecycle but leaves the label
collision in place. [M4 interface and collision disposition](../../docs/implementation/M4-INTERFACES.md)
[Kernel request identity](../../kernel/src/decision.rs)

## Proposed migration boundary

Separate the immutable grant storage identity from its lookup namespace in
a reviewed ledger schema revision. Preserve the complete pre-M4 grant row,
its label, O-14 marker, provenance, uses and receipt references. Preserve
existing approval requests, challenges, decisions, revocations and audit
events. Represent any new workflow with additive records.

- Introduce a versioned, unambiguous lookup for new governed approvals.
  Bind the new storage identity to its own fresh request and consumed
  challenge. Carry existing M4 grant identities and links forward
  through the same reviewed mapping without changing their meaning.
- Record a recovery lineage entry tying the legacy collision and refused
  request to an independently authorized successor request. A successor
  needs its own identity and use-time evaluation of current scope,
  requester, agent, action, policy and deadline. Require a new human
  ceremony. Replay of the refused challenge still returns its original
  terminal outcome.
- Keep lookups by an old ambiguous label fail closed. Require caller,
  broker, ledger, revocation and audit consumers to agree on the versioned
  identity before enabling the new path. A collision report or lineage
  record conveys no authority to execute, approve or issue a grant.
- Bind the staged migration and comparison receipt to the exact stopped
  writer snapshot. Compare stored rows, references and historical refusal
  outcomes before enabling writes. Classify an unknown commit from
  durable migration and recovery state before any retry. Old readers
  may be admitted only for a profile proven compatible. Once a new
  writer has admitted new decisions or effects, recovery must account
  for those writes and their receipts.

The disposition still needs a reviewed identity and schema contract.
The current grant label is a primary key with references from both
historical and active tables. A direct row rewrite or a fallback from
a new lookup to the legacy label would change the meaning of those
references. [SQLite ledger schema](../../persistence/sqlite/src/schema_v6.sql)

## Successor identity and consumer contract for review

The decision to review is whether a new, independently evaluated submission of
the same action may recover under the same policy after a legacy collision.
The kernel derives the approval reference from the action, scope, principal,
capabilities and bundle. A new connection, request ID or client idempotency
key can change the sealed request fingerprint while leaving that approval
reference unchanged. The current store returns the existing request for the
reference. A new reference derived by changing the policy or action would
exercise a different decision. [Kernel derivation](../../kernel/src/decision.rs) ·
[Request insertion and ceremony](../../persistence/sqlite/src/approval_store.rs)

The proposed contract retains the kernel reference as the decision binding and
assigns a distinct storage ID to each authorized successor. The stopped-ledger
migration records the historical grant label, its O-14 marker, source request
and terminal collision challenge, scoped to the verified source ledger.
The new lookup key includes the lookup version, ledger identity and successor
storage ID. It resolves to a unique new storage label. Old callers presenting
the historical label continue to reach only the historical refusal.

The broker must freshly obtain `require_approval` for the successor under the
current policy and deadline. The new displayed and authenticated ceremony
context binds both IDs, the new sealed-request fingerprint, current
requester and agent, exact action and scope, and the collision lineage. The
original challenge, request, label and historical uses stay addressable.
Only a fresh consumed ceremony for the new context may create its grant.
A unique decision, grant, challenge and successor lineage must commit in
one transaction. Exact retries read that decision. A conflicting retry
cannot create another grant.

Both reservation and dispatch must match the successor's exact request
fingerprint in addition to the existing grant-binding, scope, agent,
revocation and expiry checks. Revocation must target that same storage
identity. A retry of an old receipt or terminal ceremony must follow its
original identity at readback. Current `approval_link` joins the consumed
challenge, decision, grant and approved request by one request ID. Both
that join and the use-time consumer must verify the new bindings before
admitting the successor namespace. The current request-context decoder
and grant issuer require matching versioned changes, and the stopped
migration must reject incompatible readers before writer activation.
[Approval link and historical replay](../../persistence/sqlite/src/approval_store.rs) ·
[Grant construction and use-time validation](../../broker/src/grants.rs)

## Disposable qualification fixtures

Use a marked pre-M4 grant with both a carried use and an audit reference.
Reproduce the conventional approval refusal, record the before-state
snapshot, then compare every carried row and reference after migration.
Check that stale, wrong-scope and already terminal requests remain
closed. Confirm that a separately authorized successor has distinct
grant and challenge bindings and that concurrent retries leave one
successor issuance. Exercise interruption before commit, after commit
with a lost reply, and before reader activation. Require the same
historical audit and refusal results after replay and prove that the
old grant never enters reserve or dispatch.

The offline `compare_carried_history` fixture binds the stopped-writer
source snapshot and expected target schema, then compares the exact scope,
stable row identities and canonical row content commitments. Its input is
the carried historical projection, including the complete stored grant
row, request, challenge, uses, receipts, decisions, revocations and audit
references. Use the same reviewed canonical projection for both readers.
Its contents must cover the original label and marker, terminal refusal
and historical reference bindings. Keep additions in the new namespace
outside this historical projection and verify them separately. The returned
comparison binds both snapshot digests and per-category counts. Tests cover
row loss, tampering, unexpected additions, remapping and scope mismatch.

Use `project_history` to build comparisons from normalized fixture reader
exports. Each export has a contract, tenant, project, schema digest and rows.
Each row carries its kind, ID, exact scope, full normalized content and
references to rows in the carried projection. Duplicate identities and links,
foreign rows and unresolved links are rejected. Independent readers may emit
rows and references in any order. Changing a retained link changes the row
commitment even when the referenced row still exists. Bind the source
snapshot digest and target schema independently before comparing. The
projection format is for rehearsals and leaves the production schema and
export mappings subject to review.

Capturing consistent durable projections and their independent provenance,
checking complete table coverage, and recording the migration receipt
remain dependent on the reviewed schema and staging adapter. This fixture
does not issue grants, modify an old challenge or choose a storage namespace.
