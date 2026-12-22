# Recall durable storage contract draft

Recall is advisory. Its storage and graph interfaces carry observation,
provenance and consent records. Access to those records depends on the
caller scope and trusted time supplied at the reviewed service boundary.

| Operation | Transaction and read boundary |
| --- | --- |
| Import | In one scope, bind each immutable revision to its exact evidence, content digest, consent and retention deadline. Compare the expected head and enforce contiguous revisions. Commit the new head with its exact revision and edge rows. An identical retry can return the existing import result. |
| Revoke | Bind the event to exact scope and consent. Publish the revocation in the same transaction that advances the authoritative view. Reads using a previously cached graph projection must recheck current consent and scope before returning content. |
| Retain | Advance a monotonic per-scope sweep watermark in the same transaction as payload removal and edge removal or invalidation. Preserve the minimal lineage and digest commitments needed for idempotent replay and successor checks. Refuse new payloads already covered by the watermark. |
| Delete | Remove current and retained content, incident edges and now-unused consent details within the same visibility transaction as the lineage tombstone. Keep tombstone identifiers sufficient to refuse reimport and consent reuse. Apply the reviewed deletion policy to replicas, backups, indexes and queued projection updates as separate physical erasure checks. |
| Traverse | Pin one authoritative scoped view. Start at the visible current revision and follow only visible current endpoints with exact revision-bound edges. Check budgets and response bindings before returning context. A graph outage reports unavailability. |

When the graph adapter is a separate store, revision, revocation and deletion
state must come from the authoritative store. A projection needs a scope and
revision watermark before it can be used. Queued projection updates should
carry the minimum identity and version information needed to fetch current
authorized content, so retries after revocation or deletion cannot restore
content from an old message. Advance visibility only after a durable commit
and reconcile any lost reply using the scoped operation identity.

Use disposable fixtures to check interruption around import, purge and
delete commits, concurrent revisions, revocation while a projection is stale,
and backup restore after deletion. Physical erasure, source digest
verification and backend isolation require the applicable integration gates.

## Projection read boundary

The authenticated service resolves the caller's tenant and project, checks read
authorization, and supplies trusted time. The projection returns a bounded
advisory walk with its exact scope, authoritative store identity and applied
revision. The service validates the response structure and then opens a fresh,
read-consistent authoritative snapshot in the same scope and at the same
trusted time. The snapshot read is the visibility decision point. This order
covers a revocation or deletion that commits while the projection is answering.

A different scope is a contract error. An absent backend or a different store
identity or applied revision yields an unavailable observation with no content.
An exact binding still requires the origin and every returned memory to match
the authoritative current visible head, and every returned edge to match
the authoritative revision-bound provenance. A legitimately missing origin
is a successful empty observation. The service may omit other results according
to its advisory ranking and budgets. Stale queued projection work and backup
restore must never bypass the current authority check.

The offline management fixture serializes graph changes and revision advances
with snapshot acquisition. The durable adapter must pin the store identity, revision, authenticated scope and
visibility queries in one storage read transaction, including after reconnect
or restore. Real authentication, projection delivery, trusted time and durable
store identity assignment require protected integration qualification.

The `authorized_projected_walk` fixture models the service read entry point.
Its session identity comes from the service's authenticated caller context.
The injected authorization port resolves that session against the exact
requested scope and supplies an authorization revision and observation time.
A denial or a differently bound admission stops before either backend is
called. Both backends use the admitted time. Before returning any advisory
result, the service checks that the same scoped admission still holds. A
permission change during graph processing withholds the result, independently
of changes to Recall consent. The fixture tests this ordering with a synthetic
authorization provider. Protected integration must bind the port to the actual
session lifecycle, exact authorization revision and trusted time.

## Projection source boundary

`SQLiteRecall.projection_snapshot` is a transaction-pinned source for
projection rebuilds. The caller supplies the exact expected scope, store
generation and revision, a trusted observation time and topology limits.
The source checks the binding in the same verified database snapshot used
to build the result. An advanced authority revision or an exceeded topology
limit refuses the entire export.

The payload consists of current head identifiers, revisions, visibility
intervals and exact revision-bound edges with evidence references. It
contains no memory text or consent subject identifiers. The source excludes
deleted, purged and superseded revisions. It omits a node when its consent
or retention has ended at the supplied time and omits an edge when its
endpoints have no overlapping visibility at or after its evidence timestamp.
Future starts remain explicit so the consumer can enforce the intervals.

Projection consumers must stage the complete topology and advance their
applied watermark in a single commit, refuse stale generation publication,
and reject reads based on time before the export's observation time. The
fresh authority read remains the release boundary for visible content and
evidence. Protected delivery and physical deletion from an external store
remain subject to the applicable integration and qualification gates.

## Independent SQLite adapter

`SQLiteRecall` provides a local backing for the existing transition contract
and implements `AuthorityReadPort`. A database belongs to one exact scope
and store generation. It uses a versioned materialized state and SHA-256
integrity check, with revision, visibility changes and cleanup receipt in
one SQLite transaction. Import and revocation require the current expected revision. Exact replays
against that revision leave the durable view revision unchanged, preserving
the projection binding and outstanding cleanup previews.
An identical cleanup plan returns the durable receipt after reconnect.
Retention and deletion remove retained payloads and unavailable edges from
the current state, preserving minimal revision and consent tombstones.
The adapter initializes the database in a temporary directory on the same
filesystem, publishes the committed file exclusively at the requested path,
and syncs the destination directory before reporting successful creation. A
preexisting SQLite journal, WAL or shared-memory sidecar at the destination
causes both creation and standalone backup publication to refuse the path.
The caller owns the destination directory and coordinates its writers.
A directory sync error leaves publication uncertain. Reopen the requested path
and verify its exact scope and store generation before deciding whether to
resume initialization. Creation remains exclusive on retry.
It opens existing files in explicit read or read-write mode. It also implements the local
`ProjectionReadPort`. The graph traversal and its scope, generation and
revision binding come from the same read transaction. The service can verify
that result through a fresh `AuthorityReadPort` transaction and withhold it
when a visibility change commits between the reads. Separate projection
delivery and trusted service admission still require integration.

This serializes a whole scope and is intended for controlled local replay.
Tests cover concurrent writers, constraint-triggered transaction rollback,
reopen, persisted cleanup receipts and stale projections after revocation.
The state digest detects accidental corruption. File identity and access
control, authorization and trusted time come from the caller boundary.
The deployment design must assign a new store generation after restoring an
older snapshot, invalidate older projections and apply the deletion policy to
replicas, backups and physical storage before serving data.

Import and revocation can carry a stable operation ID assigned by the
caller boundary. The adapter commits the ID, exact scoped request
fingerprint and resulting revision with the visibility change. A retry
with the same ID and request returns the original receipt after reopen,
even if a later operation advanced the view. A new operation ID for an
already-applied observation records a receipt at the existing view revision. Reusing an ID for changed
input or a different operation fails. The receipt stores a digest and
revision without storing another copy of memory text. The read-side
authentication contract still governs access. Governed callers need
reviewed operation-ID allocation and authorization before use.

`read_operation_receipt` reads the scope, store generation and receipt in
one read-only transaction. It returns the original committed revision and
request fingerprint after later updates or reopen. An initialized store with
no matching operation, including a store without an operation receipt table,
returns no receipt.

Retention and deletion can use the same caller-assigned operation IDs. The
fingerprint binds the exact cleanup plan, including the expected view revision
and, for retention, the cutoff and measured impact. An identified cleanup
commits its receipt with the cleanup transaction. Readback after an interrupted
reply requires only the operation ID. An exact legacy plan replay can register
an operation ID for recovery and retains the original cleanup revision. An
unidentified cleanup still returns the existing plan receipt.

`inspect_deletion` returns a deletion plan and its measured counts from one
durable read. The counts distinguish retained payloads, expired revision
metadata, consent bindings, revocations and affected graph edges. The read
does not advance the revision. The existing cleanup write checks that the
plan's scope, generation and revision still match before deleting the
lineage and keeping its tombstones.

`restore_checkpoint` reads the exact scope, generation, revision, verified
state digest and ordered mutation-receipt digest in one SQLite snapshot. A
coordinator can retain this checkpoint independently of the backup. A replay
that adds a receipt without advancing visibility still changes the checkpoint.
`stage_backup` uses SQLite's online backup API to produce a standalone copy
in DELETE journal mode regardless of the source journal mode. It verifies
the copy against the coordinator's exact checkpoint, syncs it, and publishes
it exclusively into the destination directory. A busy source or a changed
state or receipt set causes refusal before publication. If directory sync
fails after publication, reopen and verify the published file against the
retained checkpoint before resuming. Cross-store coordination and backup
erasure remain the responsibility of the authorized coordinator.
`verify_restore_candidate` checks an offline staged database against the supplied
current checkpoint using a read-only transaction. A stale copy that precedes
deletion, revocation or retention is refused. Restore activation requires the
coordinator's live fencing, independently retained current checkpoint and new
store generation. Existing physical-erasure and restore policies still apply.

The Rust Neo4j read performs the bounded walk inside the verified SQLite
read transaction. It decodes visible payloads as the walk reaches them.
Checkpoint and restore projection operations use the validated topology and
ordered receipt journal directly. All three paths hash the full version-one
state image from the current SQLite row and validate its scope, store and
revision. Detached authority views continue to retain the visible payloads
from their pinned read. The version-one single-row format still incurs
linear hashing cost per fresh read.

The Rust SQLite writer can revoke an existing consent at a supplied
effective time. It locks the scoped authority for writing, validates its
current state and checks the expected revision. The state update and the
version-one mutation receipt commit together. Retrying an operation ID
with its original arguments returns the original receipt even after a
later revision. An additional operation recording the same effective
revocation time can produce a journal-only commit. A replacement time
for an already revoked consent is refused.

For projection delivery, the Rust graph writer takes the authorized scope,
store generation, revision, observation time and predecessor checkpoint.
It opens the current SQLite authority before publishing the payload-free
topology. Superseded queued revisions fail before a graph write. A source
change racing graph publication remains subject to the fresh authority
check on every read. The deployment supplies the authorized management
identity, trusted time and fenced delivery process.

The Rust writer also reconciles scoped version-one memory and edge batches,
previews retention and deletion, and applies their exact revision-bound plans.
Reconciliation fingerprints bind consent, content commitments and ordered
input records. Reimport checks retained and expired revisions. Prospective
images pass the same content, lineage, tombstone, consent and provenance
checks as fresh authority reads before the transaction commits. Retention
moves expired revisions to payload-free history, advances the watermark
and removes affected edges. Deletion removes all revisions, incident edges
and revocations for the lineage and preserves memory and consent tombstones.
The writer checks the recorded retention impact before committing a cleanup
receipt. The local state transition requires separate physical-erasure
qualification for storage media, projections, replicas and backups.
