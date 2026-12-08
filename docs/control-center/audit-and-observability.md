# Control Center: audit and observability model

The audit model extends the [observability contract](../architecture/observability.md).
Current read and retention boundaries are recorded below.

## Four data classes

| Class | Examples | Writer | Mutability | Retention and deletion | Control Center access |
|---|---|---|---|---|---|
| **Security audit records** | Decisions, approval requests and grants, permit issue and consume, effect intents and receipts, policy publish and activation, management mutations, key lifecycle | Kernel, broker, approval service, registry, management service, inside the governing transaction | Append-only, hash-linked; never edited | Retained for the configured minimum (default 1 year local, policy-defined in enterprise). Removed only by retention expiry of whole segments, recorded with a signed tombstone; legal hold blocks expiry. **Never removed by knowledge or memory deletion** | Read, search, explain, export with integrity proof |
| **Operational logs** | Component logs, warnings, job output | Every component | Append; rotated | Size- and age-based rotation (default 14 days local) | Read, search, filter; levels configurable except security audit |
| **Metrics and traces** | Latency histograms, counters, OpenTelemetry spans | Every component, best effort | Aggregated, sampled | Short retention (default 7 days local); loss tolerated | Dashboards, trace view |
| **Knowledge and memory content** | Source documents, chunks, embeddings, graph nodes and edges, memories | Knowledge and memory services | Versioned; editable; deletable when eligible | Per source and per memory retention, consent and project rules ([lifecycle semantics](lifecycle-semantics.md)) | Browse, edit, archive, delete |

Rules:

- Telemetry failure never blocks a security audit write or changes a decision; security audit failure on a privileged path blocks the effect (existing observability rule).
- Security audit records carry **digests and references, not content**. A decision references a knowledge chunk by id and digest, so deleting the chunk leaves an intact audit record that says the referenced content was deleted, when and by whom.
- Personal data in audit is limited to principal ids. Where erasure law applies, principal display data lives outside the audit chain and is erased there; the audit keeps a pseudonymous id.

## Correlation

Every record carries `trace_id`, `request_id`, `tenant_id`, `project_id` and, where applicable, `attempt_id`, `grant_id`, `permit_id`, `policy_sha` and `state_revision`. The timeline view joins on these keys in causal order (CC-A03). Traces may be sampled; the security audit chain is never sampled, so a timeline is complete even when spans are missing, and the UI marks missing spans as "trace not sampled" rather than hiding the gap.

## Attempted versus executed

| Effect state | Meaning | Display |
|---|---|---|
| INTENT | Broker reserved the attempt | Attempted, not executed |
| DISPATCHED | Effect adapter called; no receipt yet | In progress, or UNKNOWN after timeout |
| COMPLETED | Receipt recorded | Executed |
| FAILED | Receipt records failure | Attempted, failed |
| UNKNOWN_RECONCILE | Crash or timeout between dispatch and receipt | Needs reconciliation; never shown as executed |
| REFUSED | Broker refused before dispatch | Not executed, with refusal code |

Unmediated operations are shown separately, from host coverage data and any host-reported events, labelled UNMEDIATED and excluded from governed totals (CC-A05).

## Why did this happen?

The explanation service builds a deterministic explanation from recorded records only (CC-G06):

| Subject | Explanation inputs | Output |
|---|---|---|
| Decision | Decision record, policy bundle sha and version, matched rule ids and their text, request attributes used, approval state, deadline | Status, the deciding rule and its precedence, what would change the outcome (for example "an approval from role X"), links |
| Effect | Intent, permit, grant, receipt, reconciliation | Which authorization enabled it, what was executed, any mismatch |
| Failure | Error record, component health at that time | Cause, affected component, recovery step |
| UNAVAILABLE | Health and dependency records | Which dependency was unavailable and the fail-closed posture applied |
| Retrieval result | Retrieval inspection record | Filters, ranking factors, abstention reason |

Constraints: no model call is required to produce an explanation; model-generated summaries may be offered later only as a separately labelled, optional aid and never as the cause (CC-SEC-11). An explanation for a DENY never reveals content from a scope the viewer cannot access.

## Bounded operational data

All audit and log queries are paginated and time-bounded (CC-G02). Exports run as jobs. Dashboards read pre-aggregated metrics, never raw audit scans.

## Retention implementation boundary for CO-M4X-03 and ENT-03

The audit owner needs a closed segment whose scope,
record range, chain commitment and last event time can be revalidated at
expiry. It also needs the current retention policy and legal-hold state
for that range, and a separately authorized tombstone signature bound to
the same segment. A change to a hold must serialize with the expiry
decision. The surviving tombstone and chain anchor must support readback
after a lost commit response. The one-year local minimum expresses an
age rule. It confers no signing authority. [Audit data model](../architecture/data-model.md)

- The SQLite approval ledger keeps challenge and ordering references for
  decisions, grants, revocations and signoffs. The PostgreSQL ledger
  appends scoped refusal and clock events under the current writer epoch.
  The PostgreSQL segment owner can close and export scoped ranges of
  this stream. Historical rows can lack an observation time. The stopped
  local SQLite ledger owner can close and reverify the approval-event
  segments described below. [SQLite references](../../persistence/sqlite/src/schema_v6.sql) ·
  [PostgreSQL audit writer](../../m10/postgres/ledger_foundation.sql) ·
  [Segment publication](../../m10/postgres/audit_segments.sql)
- The management audit reader exposes a read-only replica or a projection
  of draft mutations. The publication registry replays its complete
  hash-linked audit to recover its head. The scoped access-review export
  can be verified against an independently retained digest. Each serves
  its own read or recovery purpose. [Audit reader](../../m6/management/src/audit.rs) ·
  [Registry recovery](../../m6/publication/src/store.rs) ·
  [Access review](../../m9/access_review.py)
- The broker key registry assigns ingress, permit, acceptance record
  and runner attestation keys. None signs an audit expiry.
  The Security auditor may create an export. The Installation admin has
  no authority to delete security audit records. Recall retention governs
  memory content and the backup retention planner selects recovery
  generations. [Key purposes](../../broker/src/keys/source.rs) ·
  [Role contract](trust-and-authorization.md) ·
  [Backup retention](../../m9/backup_retention.py)

Closing the retention transaction requires the audit segment owner, the
authority that places and releases holds, and the issuer and verification
policy for tombstone signatures. ENT-01 supplies the deployment-specific
responsibilities and retention. D-063 reserves changes to authorization
and protected key provisioning for the owner. Both implementation rows
remain open. [Named scope](../implementation/TASKS.md) ·
[D-063](../implementation/DECISION-LOG.md#d-063-autonomous-ordinary-engineering-for-the-full-writ-v2-architecture-owner-2026-12-03)


### Local approval-audit segment maintenance

Run the shipped `m12/migration-fixtures/local_audit_segment.py` as the stopped
ledger's OS owner. Supply the independently identified ledger ID, exact tenant
and project, and one retained approval event sequence in that scope. Use a
private archive directory owned by the same account. The command acquires
the broker's canonical ownership lock and checks the production v6 or v7
schema. It reads committed WAL when present and leaves a clean stopped
ledger image and its owner epoch untouched.

```sh
python3 -E -B m12/migration-fixtures/local_audit_segment.py close \
  --source "$ledger" --archive-dir "$archive" --ledger-id "$ledger_id" \
  --tenant "$tenant" --project "$project" --scope-event "$reference_event" \
  --after 0 --through "$last_sequence"
```

Keep the returned SHA-256 commitment independently. The first range starts
at zero. Each subsequent range starts at the preceding `through` sequence
and takes the previous range's start and retained digest in `--previous-after`
and `--previous-sha256`. A range spans at most 256 source sequence numbers
and 4 MiB of canonical bytes. A range containing only other scopes closes
with zero events. `verify` takes the same arguments plus the retained
`--sha256` and reads the exact range again. Retrying `close` either recovers
identical bytes or refuses. Extending the chain rechecks the preceding
segment against the source. Earlier segments can be reverified individually.

The private archive binds every column of each scoped `approval_events` row,
the digest of its exact referenced `ledger_sequence` row when present, the
latest recorded event time and the preceding archive digest. Global ordering
reference text stays in the ledger. A segment is an owner-maintained copy.
The original decision, grant, signoff, revocation and ordering evidence stays
in place. User-facing exports require the existing scoped Security auditor
authorization. Source expiry still requires a current retention policy,
serialized hold checks and a separately authorized signed tombstone.
[Owner command](../../m12/migration-fixtures/local_audit_segment.py)

The same stopped-owner command closes workflow and administration histories
with `--stream workflow` or `--stream administration`. Select the retained
`--scope-event` and the bounded interval from that stream's own sequence.
Each stream has a separate scope-bound archive name, contract and predecessor
chain. The default approval archive and its historical commitments are
unchanged.

Workflow archives preserve every scoped transition row, including its state
and revision. For each recorded promotion receipt the closer reads the
matching tenant, project, workflow, revision, idempotency key and request
fingerprint. A recorded acceptance ID must join its corresponding consumption
to that same request. Workflow rows have no recorded event time or global
sequence number. Those fields remain null. A transition with no recorded
acceptance ID retains that absence.

Administration archives preserve each scoped operation, operator, issuer,
channel, original evidence reference and recorded time. A managed evaluator
publication that embeds a global sequence must match the authoritative
ordering row at that sequence. Ordinary repeated operations can share
identical target text and have no global sequence link in the source row.
Their global order remains unknown. Neither stream establishes a relationship
to an advisory source or Recall record from a coincident digest.

Use `--stream decision` to close the human decision owner's rows in
`approval_decisions.seq` order. The operator derives scope from the durable
approval request and verifies the consumed challenge's operation, principal,
scope and target. The archive binds the original decision, credential
identifier, recorded decision time, the decision's ordering reference and
any issued grant link. A missing request in the interval, a changed grant
or an ambiguous order refuses closure. The operator reads no ceremony secrets.
Approval decisions and their links are permanently retained under CO-M4X-03.

### Scoped PostgreSQL retention

Apply `m10/postgres/audit_retention.sql` after `audit_segments.sql`. The
deployment owner provisions one policy for the tenant/project with its
minimum retention days, distinct hold and verification logins, and the
SHA-256 of the independent signer's Ed25519 public key (RFC 8410 DER
SubjectPublicKeyInfo). Give the hold login only `set_audit_hold`, the
verification service `audit_expiry_statement` and
`record_audit_expiry_verification`, and the scoped segment custodian
`audit_expiry_statement`, `expire_audit_segment` and `read_audit_tombstone`.
These operations also require schema USAGE. Protect the verification
login as a service credential. It can attest verification, so access to
that credential belongs within the independent verifier's trust boundary.

A hold names the exact closed range, its digest, the case ID and the prior
hold revision. Repeat the same placement or release to recover its receipt.
The independent signer signs the exact bytes from `audit_expiry_statement`.
With the separate verifier's authenticated libpq configuration, run
`verify_audit_tombstone.py --tenant T --project P --after N --public-key
issuer.der --key-sha256 PIN --signature statement.sig`. The verifier
checks the independent pin and detached Ed25519 signature before recording
its attestation. The signer key stays with its issuer. The custodian submits
the signed bytes and segment commitment to `expire_audit_segment`.

The transaction takes the writer's scope lock and checks the current
policy, hold generation, trusted floor, database observation time, range
and signature attestation. Every event in the closed range must be an
eligible scoped refusal with a recorded time and without failure detail.
Expiry preserves the segment anchor, original sequence numbers and a signed
tombstone in one transaction. FKs preserve owner references. An exact retry
or `read_audit_tombstone` with the scope and pinned segment digest recovers
the surviving bytes. Scope owners, hold placement, release and verifier
credentials are deployment inputs. The disposable PG17.12 run used
separate logins and an independent test key; it exercised an actual
concurrent hold, signature rejection, a stale release, atomic 256-event
expiry and tombstone recovery.

### Local transient verifier-state compaction

The native Linux stopped-owner command `compact_local_ceremonies.py`
prepares a bounded range of private verifier payloads and applies a detached
Ed25519 tombstone. It checks the exact v6/v7 schema, ledger ID and current
policy commitment provisioned in the ledger by the deployment owner. The
operator has no enrollment command. For a configuration profile with contract
`writ-local-ceremony-retention/1`, supply `ledger_id`, literal `tenant` and
`project`, `policy`, integer `retention_days` (at least 365), and distinct
`hold_public_der` and `tombstone_public_der` as lowercase hex RFC 8410
Ed25519 public keys. The admission key in `meta` is
`audit-retention-v1/H/admission`, where H is SHA-256 of the canonical
ASCII JSON array of ledger ID, tenant and project; its value is the
independently approved SHA-256 of the exact profile file.

Use `prepare-hold --case ID --revision N --action place|release` to obtain
the canonical bytes for the hold authority. Apply its signature using
`hold` with the same arguments and `--signature FILE`. Every operation
takes `--ledger PATH --profile FILE --profile-sha256 PIN`. Holds cover the
literal scope and serialize with compaction under the actual owner lock and
an immediate SQLite transaction. `prepare --stream challenge|registration
--after EXCLUSIVE_ID --through INCLUSIVE_ID` returns the closed range's
signature input without private ceremony data. It requires the persisted
trusted floor to cover the complete retention period after each ceremony
deadline. The tombstone signer signs those exact bytes. Use `compact` with
the same inputs and its detached signature. `read-tombstone` revalidates
the signed receipt and residual owner rows. Compaction keeps the receipt and
clears the eligible payloads in one durable transaction.

Only refused challenges without references from protected owners or a legacy
label collision, and never-finished registrations with a scoped, consumed
registration-start ceremony can qualify. The latter keep their issued
status, creation options and replay links. Consumed challenges, expired
challenges whose finish path still invokes the verifier, and unscoped
historical refusals and bootstrap registrations retain their history.
The 256-record closure exercise freed SQLite pages, preserved identifiers,
and refused changed signatures, an active hold, an unadmitted policy,
a live owner, a live challenge, a protected collision and an insufficient
retention age. File-level erasure and recovery of old generations remain
deployment obligations.

### Local read-session denial segments

A failed anonymous read-session begin with the broker's plain
`PERMISSION_MISSING` code records its trusted observation time alongside
the original denial sequence in the same SQLite transaction. This operation
belongs to the broker's existing global read-session domain. It carries no
tenant, named subject or project attribution. Historical denials without an
owner-observed time remain ineligible.

For this stream the policy owner admits the literal global scope
(`tenant` and `project` both `*`). Use the same hold, signature and durable
retry workflow above with `--stream read-session-begin-denial`. Bounds are
canonical decimal denial sequence numbers, exclusive then inclusive. Every
sequence in the interval must be present, explicitly recorded by that producer,
past the configured minimum age, and free of a linked failure record. A
global-domain hold blocks the transaction. The signed tombstone retains the
complete contiguous sequence range, original shared denial code and a
commitment over the ordered observations. Expiry preserves the broker's
lifetime refusal count and SQLite's sequence allocator. Subsequent refusals
cannot reuse expired sequence numbers.

### Enterprise security-event owners

Apply `security_owner_audit.sql` after the scoped segment and retention
migrations. The existing scoped segment custodian closes, exports and
revalidates the same bounded hash chain. Ordinary application logins receive
no permission on the source view, trigger helpers or anchor table.

Enrollment, withdrawal, registrar links, challenge issue and authenticated
challenge verification are separate facts. A review exports the verdict
selected for the challenge as `review_intent`. A final human decision or
executable grant requires its own decision owner. Key admissions record the
admitting tenant, project, epoch and login inside the fenced transaction;
key revocations retain their original scope and time. Admissions predating
this migration have no recorded admitting scope and cannot be included in
a tenant's export. Existing attributable source rows enter as historical
observations, with unknown original audit recording time and ordering.

The per-fact record exports bounded identifiers, authorization references
and digests for sensitive fields. It excludes nonce, token, credential,
raw identity links and free-text revocation reasons. Its anchor commits
the canonical fields and scope. Readback joins to the underlying owner
and refuses a missing row or changed source commitment. Preexisting audit
segment bytes remain stable. All these new facts are retained. The
PostgreSQL 17.12 disposable run read all eight fact kinds from actual
registrar, verifier and key transactions, reproduced exact export bytes,
and refused an unbound reader, incorrect segment pin and altered source.
