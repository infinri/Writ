# PostgreSQL storage contract draft

Status is proposed for architecture review. Implementation and qualification
depend on the reviewed design, the verified M3 effect/reconciliation model
and applicable M9 operations evidence.

## Required transaction boundaries

| Operation | Atomic write and identity requirements |
| --- | --- |
| Reserve | Verify the scope and current fence, read the receipt keyed by tenant and idempotency key, and apply the broker's fingerprint and effective grant comparison. For a new approved request, commit grant use, receipt, reservation event and tenant quota charge in one transaction. Invalid receipt identities and other refusals leave grant use and quota unchanged. |
| Dispatch | Check current fence, receipt status, exact fingerprint and effective grant. Revalidate the grant and its recorded use. Bind a fresh permit and commit the intent and event ahead of any external effect. |
| Observe | Check the expected receipt and transition from dispatched to the observed terminal outcome. Record its event and release the outstanding capacity atomically. |
| Reconcile | Acquire the reviewed cross-process coordination gate, read pending receipts and verify exact tenant, scope, fingerprint and permit binding against independent effect observations. An unresolved observation retains the charge and moves the receipt to unknown-reconcile. A resolved observation writes the terminal status and releases capacity. |
| Ownership | Treat the epoch as durable, monotonic and checked against all transitions of the corresponding worker authority. Connection loss and an unknown commit require state discovery under current authority. |

Review whether a bounded single-owner PostgreSQL profile should precede
multi-worker operation. Evaluate transaction isolation with real competing
transactions. Candidate coordination is a fixed lock order and scoped row
updates with unique constraints on receipt identity, consumed grant-use
identity and permit identity. Review locking of missing rows, serializable
snapshot failures, deadlock handling and lock scope. A known rollback may
permit retry through the same broker operation under current authority.
An issued commit with an ambiguous result requires durable receipt discovery
and applicable reconciliation. A dispatched or unresolved receipt cannot be
sent back through dispatch. The PostgreSQL transaction and fencing design
must account for an external effect that is already in flight when ownership changes.

## Migration and compatibility contract

Record the source dialect, exact schema revision and schema fingerprint, target
dialect, target schema revision, and admitted reader/writer versions. For a
same-store upgrade, independently verify both runtimes against the expanded
schema before switching writers. When moving from SQLite to PostgreSQL, define
a separate staged conversion and reconcile every authoritative table against
a verified, consistent source snapshot. In both cases, reject unsupported
source versions before staging durable changes. Review a PostgreSQL schema
versioning mechanism separately from the SQLite ledger's schema metadata.

Compare source and target scoped receipt identities and statuses, grant
provenance and consumption, permit references and counter high-water marks,
trusted time, approval/revocation history, and audit event bindings and
sequence. Preserve unresolved receipts and unknown outcomes unchanged. Check
the quota invariant against all carried in-flight receipts before admitting
writes. Reject ambiguous mappings or conflicting authoritative records and
retain independently verified source evidence. Keep old readers usable during
the allowed rollback window. A reversal after the new writer admits changes
requires an independently reviewed recovery path covering those writes.
Persist the target writer admission decision with the migration identity,
exact target schema, and current ownership epoch before that writer can
admit writes. If the admission acknowledgement is lost, use a fresh read
under the current fence to recover the durable admission decision. A matching
inventory digest alone cannot establish whether admission committed. The
offline rollback model treats unknown admission as a discovery step, including
when the current target inventory still matches the migration plan. The readback
binds the exact scope and source and staged inventory digests. The staged digest
includes the target schema. Record the current readback epoch even for an absent
admission record. A prior admission found under the current fence still requires
reviewed write recovery after ownership changes.

## Activation and evidence

Keep protected services and worker effect adapters out of model validation.
Review supported PostgreSQL and driver versions, pooling and connection
reuse, tenant scope handling, transaction timeouts, and ordinary and
privileged roles before implementing the storage adapter. A future
qualification campaign covers real process, storage and network failures;
tenant isolation across tenant switches and pooled sessions; connected
migration and backup recovery drills; independent observer outcomes; and
separate benchmark profiles with SLO and cost evidence.

- [Ledger contracts](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/broker/src/store.rs)
- [Enterprise readiness acceptance constraints](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/security/ENTERPRISE-READINESS.md#postgresql-acceptance-constraints)

## Takeover accounting

Within the ownership-change transaction, compare the recorded ownership epoch
against the caller's observed epoch. Reconcile durable quota totals from all
reserved, dispatched and unknown-reconcile receipts before publishing a
successor. Confirmed receipts retain their identity and any allocated permit
for discovery, while carrying no outstanding charge. Check uniqueness of
receipt keys within a tenant and permit identities across scopes, with every
allocated permit below the durable high-water mark. A missing or conflicting
charge, scope binding, receipt identity or permit leaves the ownership epoch
unchanged. Closing an unresolved receipt still requires the observer evidence
for that exact receipt and permit. Record the accounting result and new
ownership epoch in one durable transaction.

The independent takeover model can bind the transition to an exact caller
operation ID. The recorded result includes that ID, the predecessor epoch,
the committed successor epoch, and the reconciled quota counts. A fresh
snapshot under the current fence can read the result after a lost reply
or a subsequent takeover. An advanced epoch alone cannot identify which
takeover committed. The PostgreSQL design still needs to review operation
ID allocation, authenticated owner binding and receipt retention.
