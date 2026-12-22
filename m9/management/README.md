# Local knowledge and Recall management

For a concise guide to installed CLI arguments, HTTPS family routes and response codes, use the CLI and API reference in the source documentation. The procedures below cover owner configuration and profile-specific operations. For this revision, see `docs/interfaces/README.md` in the source checkout.

Build with `cargo build --locked --manifest-path m9/management/Cargo.toml`.
The `writ-manage-local knowledge MANAGEMENT_DB CREDENTIAL_FILE` and
`writ-manage-local memory MANAGEMENT_DB CREDENTIAL_FILE` commands accept
one JSON request on standard input and return the shared `/manage/v1`
response. The launcher selects all paths and the credential. Keep the
identity catalog, credentials, selected stores, and their directories
under their respective trusted owners. The local credential must be a regular
file owned by the invoking user and private to that user (for example, mode
0600). The command opens it without following a final symlink. The binary has no fixture identity
fallback. The M6 publication and management labs keep their existing locks.

The native Linux archive installs the same management executable under `bin/writ` and `bin/writ-manage-local`. For headless access, run `writ FAMILY MANAGEMENT_DB CREDENTIAL_FILE` and supply the same scoped JSON envelope that the HTTPS API accepts at `/manage/v1/FAMILY`. Both names carry the same digest in the signed file inventory.

The native Linux archive supplies these store and grant schema files at the
relative paths used below. The respective store owners control their
installation and retain responsibility for credential and grant provisioning.

Set `WRIT_MANAGEMENT_IDENTITY_DB` to the absolute path of the current
management identity catalog. Knowledge and memory reads require a human
management Viewer in the requested tenant and project. The service holds
the credential and grant through the operation and checks expiry again
before returning an observation.

## Activity and audit

Use `writ-manage-local audit MANAGEMENT_DB CREDENTIAL_FILE` for scoped
`audit.search`, `audit.timeline` and `audit.explain`. A human Viewer or
Security auditor in the requested tenant and project can read these events.
Select exactly one source in the trusted launcher. Set
`WRIT_MANAGEMENT_AUDIT_SOURCE=draft-owner` to read actual committed draft
receipts in the management store, or set `WRIT_MANAGEMENT_AUDIT_DB` to the
absolute path of the separately maintained read-only event replica. Its
owner supplies the [replica schema](../../m6/management/src/audit_replica.sql)
and scoped causal sequence. The draft owner records its own mutations only.

```json
{"version":"/manage/v1","scope":{"tenant":"team","project":"docs"},"operation":"audit.timeline","request_id":"request-7","limit":50}
```

Use `after` with the returned `next` sequence to continue a list. To inspect
one record use `audit.explain` with its `event_id`. Add `--html` for the
same redacted events, recorded effect states and explanations in the
Control Center. The native distribution supplies its stylesheet at
`m9/ui_assets/common.css` for the shell’s same-origin `/common.css` route.
An interrupted dispatch shows `UNKNOWN_RECONCILE`. The
separate `identity.grant-history` export still requires a Security auditor.

### Inspect a committed workflow transition

The scoped **Inspect a recorded workflow transition** screen and the `audit.transition`
CLI/API operation accept the workflow archive's positive `sequence`. The selected
audit replica supplies the recorded source and destination states, revision, promotion
receipt, original request fingerprint and consumed acceptance-record ID. Missing
historical fields remain unrecorded. Optionally select the bounded, owner-retained M6
`writ-transition-capture/1` file with `WRIT_MANAGEMENT_TRANSITIONS`. The read joins
its complete request fingerprint, scoped consumed record, workflow, states and revision
to the committed event and checks the record's internal digest. The screen identifies
criterion status, evaluator trust and mandatory classification as claims from that capture.
A mismatched fingerprint or two captures of the same scoped record and fingerprint
refuses that join. Other requests that presented the same record retain their own
fingerprints.

For original authorization and evaluator evidence, close, verify and project the
separately pinned `--stream workflow-evidence` range. For a promotion with the
broker's transaction-bound authorization companion, the readback includes the actual
kernel decision and reason, policy binding, and digest of the consumed grant when
one was required. Each retained criterion identifies its registered evaluator, trust
class and evaluation, reported result and requirement, plus any resolved evidence
digests, consumed runner attestation or linked human signoff. Model-assisted input
is displayed as advice. These fields are independent of the separately identified
claims in an M6 capture. Older receipts without that companion retain their
original limits. The readback can still establish runner-attestation IDs and human
signoffs actually consumed with the older receipt. Existing `workflow` archives
keep their original bytes. A missing proof segment leaves consumption unknown.
Any subsequent effect has its own decision, grant consumption and receipt.

The existing stopped-ledger owner closes and verifies the `workflow` stream with
`local_audit_segment.py`. The audit replica owner applies
[audit_workflow.sql](../../m6/management/src/audit_workflow.sql) once and binds the
actual source ledger ID in `audit_workflow_source(single,ledger_id)` with `single=1`.
Transfer a verified segment into the recipient's private archive directory under its
original name. Supply the independently retained SHA-256 from that exact ledger,
scope and range. The recipient can project the same archive again after interruption.

```sh
python3 m12/migration-fixtures/local_audit_segment.py project-workflow \
  --archive-dir "$archive_dir" --ledger-id "$ledger_id" --tenant "$tenant" \
  --project "$project" --after "$after" --sha256 "$segment_pin" --replica "$audit_replica"
```

### Inspect a refused workflow attempt

Use **Inspect a recorded transition attempt** or `audit.transition_attempt` with
the original positive refusal-stream `sequence`. The same archive command closes,
verifies and projects `--stream workflow-attempt`. Only a refusal with the
broker's atomic scoped companion identifies a transition attempt. Older generic
refusal codes remain in the original ledger. Their sequence numbers have no
trusted scope. The attempt and committed-event sequence namespaces are separate.

The reader shows the original request fingerprint, observed workflow revision,
requested states, recorded authorization status and reason, broker refusal, whether
a grant was presented, and whether the recorded outcome is refused or unknown.
The archive omits request IDs outside the management audit token alphabet, retaining
the exact fingerprint. Unrecorded decision, grant-consumption and evaluator evidence
stays unrecorded.
The optional M6 capture uses the same exact request fingerprint and scoped record
binding. It reports the captured criteria as claims. A delegated envelope requires
an exact envelope binding before its attached record can be attributed.

## Knowledge

Set `WRIT_KNOWLEDGE_CATALOG` to the M7 catalog directory and
`WRIT_KNOWLEDGE_POLICY` to the scoped policy owner's rollback-journal
SQLite database. Both paths must be absolute. The owner publishes the
scope, policy digest, checkpoint revision and digest, active generation,
and eligible source windows together using the
[policy projection schema](src/knowledge_policy.sql). Each window admits an
exact source and an inclusive interval of observation times. An empty
selection admits no source. Serving requires a matching catalog snapshot
and retains the policy read transaction until it has constructed the result.
The policy owner must verify current source classifications, revocations and
the retained checkpoint before publishing this projection.

```json
{"version":"/manage/v1","scope":{"tenant":"team","project":"docs"},"operation":"knowledge.search","query":"recovery"}
```

The policy publisher can install [the additive authority rank table](src/knowledge_authority_ranks.sql) on existing knowledge policy databases. It can assign a rank from 0 to 255 to each admitted authority label for the exact tenant, project and policy digest. Sources without a published rank have priority zero. The reader uses rank and admitted observation time to break lexical relevance ties. A change to an applicable rank invalidates paged inspection cursors. Existing databases can continue with equal source priority.

Search returns ranked advisory text, digests, matched-term counts, matched weights and BM25 scores in millionths. The first result meets the complete-query confidence threshold. The response also reports the weights of all query terms and of terms found in the selected index.
Use `knowledge.inspect` with the same envelope to read the applied
windows, acknowledged authority levels, eligible candidates, final ordered
scores and abstention reason. The inspector lists candidate digests in
digest order with matched terms, admitted observation, payload size and
whether the result budgets included the candidate in the final ranking.
Inspect up to 50 candidates per page using `limit`, `next_after` as
`after` and `selection_digest` as for browsing. The continuation also
binds the exact query. A legacy window without a recorded classification
shows “Unreported”.
The server limits queries to 256 bytes, 128 source windows, 500,000
postings, 50 matches and 64 KiB of aggregate matched text.

For `knowledge.browse`, submit a scoped request with `limit` from 1 to 50.
The same M7 reader enumerates the active generation after applying every
source/time window. Each row carries its digest, byte length, an admitted
source observation and a bounded UTF-8 excerpt (null for binary evidence).
The entire page shares the configured retrieval text budget. The API orders
browsing by digest. Continue with the response's `next_after` as `after` and
its `selection_digest`. A change to scope, catalog, generation, policy or
actual source windows invalidates the cursor. Search remains ranked by the
same scoped retrieval engine. Advanced detail shows the BM25 score, matched query weight and matched-term count.

### Import a document or repository

The local knowledge owner accepts UTF-8 document and repository uploads from
scoped human curators. The client reads the explicitly selected local input.
The owner receives bytes and logical relative paths. It never opens a path
from an upload or executes repository content. For existing v2 knowledge
databases, the knowledge owner installs the [import tables](src/imports.sql)
in one transaction. New databases created with `POLICY_SCHEMA` include them.

Set `WRIT_KNOWLEDGE_STAGES` to an absolute, owner-private directory (0700)
on a filesystem supporting the M7 checkpoint operations. The original
`WRIT_KNOWLEDGE_CATALOG` supplies the active generation when the scope has
a publication. The following command submits a document or a local repository,
reports progress and prints the final audit receipt.

```sh
python3 m9/knowledge_import.py "$input" --source "$source" --version "$version" \
  --tenant "$tenant" --project "$project" --management-db "$db" --credential "$credential"
```

The uploader accepts plain text, Markdown, reStructuredText, CSV, JSON,
YAML, TOML, HTML, CSS and the source extensions listed by `knowledge_import.py`.
It skips hidden entries, symlinks and unsupported repository files. A source
version has at most 512 files, 16 MiB of original content and 4,096 chunks.
File digests cover the original UTF-8 bytes including line endings. Each
chunk records its file, byte offset, byte length and content digest. Repeating
the command with the identical inputs recovers its committed revisions and
receipt, including after an interrupted upload. To start the identical
source version again after cancellation, supply a new `--attempt` number.
The uploader also honors smaller payload ceilings on the selected M7 catalog.

The `curate` JSON API accepts `knowledge.import.start`, `.upload`, `.finish`,
`.cancel` and `.status` under the same authenticated scope. Start declares
`source`, `source_version`, `kind`, `expected_files` and `expected_bytes`.
Upload sends `job`, `path`, `offset`, `file_bytes`, `file_digest` and `text`
(up to 16 KiB per call). Finish and cancel take `job`. Each mutation also
requires `expected_revision`, `idempotency_key` and `preview`. Status takes
only the job digest. The hybrid supports status and mutation previews with
`--html`. Progress, cancellation, digests, scoped importer identity and
receipts survive process restart in the knowledge owner database.

The resulting private M7 generation contains this scope's earlier active
evidence and the new source. Its receipt carries the slot, checkpoint
revision and digest, generation, source reference and observation time.
The active store and its history stay intact. The policy publisher separately
chooses whether to select that catalog directory and admit its source window.
Use the independently retained prior publication when reviewing the new
selection. Existing holds and promotion admissions remain under their owners.

Search and browse show the first verified import origin for each admitted
chunk when available. `knowledge.provenance` accepts the content `digest`
and `limit` (1–50), returning all visible file occurrences, source version,
job, importer, file and chunk digests and offsets. For a continuation pass
`next_offset` as `offset` with the returned `selection_digest`. Legacy
evidence without retained import records has no reported import provenance.

### Archive, restore, refresh and reindex sources

On an existing v2 knowledge policy database, install the import, source
health and [source lifecycle schema](src/source_lifecycle.sql) in that
order, applying each missing schema in an owner transaction. The lifecycle
schema advances the database to v3. Install the
[Operator grant schema](../../m6/management/src/knowledge_operators.sql)
on existing identity catalogs. Grant the human the role in the exact tenant
and project. Both roles use the authenticated `curate` command.

A Knowledge curator or Operator can read `knowledge.source.inspect` with
`source_ref`. A curator can submit `knowledge.source.archive` or
`knowledge.source.restore` with that reference, the current `policy_digest`
and `expected_revision`, an `idempotency_key` and `preview`. A preview
returns the typed confirmation required for the commit. Archive excludes
the logical source across its versions from scoped retrieval. Restore
evaluates the current source windows and classification admissions.

An Operator can add `--refresh PREDECESSOR_REF` to the local uploader and
supply the same source name and a new version. Use the `knowledge.refresh`
job operations to inspect, resume or cancel that refresh. The staged catalog
supersedes prior observations from that logical source and retains other
sources' observations of shared content. The original catalog remains
available for rollback under its own publication.

An Operator can submit `knowledge.source.reindex` with the same reference,
policy, revision, idempotency and preview fields. The receipt identifies
a durable queued job. Use `knowledge.reindex.status` with its job digest.
Run or cancel it with `knowledge.reindex.run` or `knowledge.reindex.cancel`,
including its current `expected_revision`, an `idempotency_key` and `preview`.
Repeat the exact run after interruption. The worker rebuilds the M7 index
from the pinned catalog and source windows. Its receipt identifies the
staged generation and verified document and posting counts. Refresh and
reindex both require the independent publisher to admit a new checkpoint.

A scoped Knowledge curator can preview deletion impact in JSON or HTML.

```sh
writ-manage-local curate "$management_db" "$credential_file" --html <<'JSON'
{"version":"/manage/v1","scope":{"tenant":"example","project":"example"},"operation":"knowledge.source.delete_impact","source_ref":"source"}
JSON
```

Omit `--html` for JSON. The owner reads the selected `WRIT_KNOWLEDGE_POLICY`,
`WRIT_KNOWLEDGE_CATALOG` and completed import/reindex checkpoints registered
under `WRIT_KNOWLEDGE_STAGES`. Configure the selected scoped Recall database
and its authenticated TLS Neo4j connection as for the memory graph. The
preview counts distinct chunks, bytes, copies, shared digests, affected
graph endpoints and relationships, stored relationships, and dependent
memories and revisions. A missing or drifted checkpoint, an inconsistent
graph or Recall state, or an expired grant refuses the preview. The
synchronous request accepts up to 32 catalog slots and 64 MiB of encoded
checkpoints combined. Exceeding either limit refuses the entire preview.

This inventory covers the selected and registered completed checkpoints.
Pending jobs and uploads must resolve before the owner starts a purge.
The purge coordinator below requires a separate custodian for historical
directories, backups and other copies outside the registered catalogs.

### Inspect knowledge health

A scoped human curator can submit `knowledge.health` to the `curate` command,
with `--html` for the hybrid dashboard. Install the
[source health schema](src/source_health.sql) once on an existing v2 knowledge
owner that has the import schema. The dashboard reports the following
conditions from the same scoped transaction.

| Class | Recorded condition |
| --- | --- |
| `conflicts` | An open human-curated contradiction links two distinct chunks verified against the same admitted checkpoint and policy. The record includes reason, author, version and time. |
| `duplicates` | Multiple indexed file occurrences have the identical chunk digest. Pass the group digest as `digest` to inspect the exact jobs, files and byte positions. |
| `stale` | The imported source observation predates the lower time bound independently published for that source. The row shows the actual observation and required lower bound. |
| `index_failures` | An indexing or validation attempt failed at the current revision of an open import. The row identifies the source, version, job, time and sanitized error. The source's later success, cancellation or revised inputs clear the current failure. |

Use `class` and `limit` (1–50) to drill into one class. Continue a class
response with its `next_offset` as `offset` and the `selection_digest`.
An intervening change to the scoped imports, failures, findings or source
windows invalidates the continuation. The server bounds database work to
five seconds. The dashboard includes administrator-visible references within
the curator's scope and returns no chunk payloads.

`knowledge.conflict.open` and `knowledge.conflict.resolve` accept
`left_digest`, `right_digest`, `reason`, `expected_revision`, `idempotency_key`
and `preview`. Opening requires two currently admitted evidence chunks. A
resolution retains the original evidence binding, including when an earlier
source has since been withdrawn. Both decisions preserve immutable history.
The finding records the curator's interpretation. It creates no policy grant.

### Edit source metadata

Run `writ-manage-local curate MANAGEMENT_DB CREDENTIAL_FILE` as the local
knowledge owner with write access to `WRIT_KNOWLEDGE_POLICY`. The ordinary
knowledge reader can continue to run with read-only file permissions. The
identity owner grants the human the scoped Knowledge curator role. On an
existing identity catalog, install the additive
[curator grant schema](../../m6/management/src/knowledge_curators.sql).
On an existing v1 knowledge catalog, its owner applies the
[source metadata schema](src/source_metadata.sql) in a single transaction.
This advances the knowledge policy database to v2. Old binaries refuse that
version. New readers also serve the original v1 read-only catalogs.

Use `knowledge.metadata.inspect` with `source` to obtain its current revision,
metadata and publication binding, including after a classification withdrawal.
Submit `knowledge.metadata.edit` with the usual tenant/project envelope,
the exact admitted `source`, current `policy_digest`, `expected_revision`
(zero for the first edit), `idempotency_key`, `title`, `tags`, `owner`,
`authority_level` and `preview`. Metadata describes the source. The owner
field grants no access. A preview returns the current and proposed fields
and the effect on retrieval. Pass `--html` for its hybrid view. Set preview
to false to commit. The same owner transaction writes an immutable revision
and audit record with the authenticated actor, server time and bound request
digest. Retrying an identical edit under the same grant returns its original
audit sequence. A changed body under that key or a stale revision is refused.

The first classification and each authority-level change immediately remove
the source's retrieval window. The policy publisher independently evaluates
the classification against its policy. If eligible, in one transaction it
writes the reviewed classification revision and policy digest in
`knowledge_classification_admissions` and republishes the exact source window.
The curator command cannot publish an admission. Other metadata edits retain
the acknowledged classification. Browsing returns admitted metadata, revision
and current source evidence together.

## Recall

The launcher supplies absolute `WRIT_RECALL_DB`, `WRIT_RECALL_PYTHON`
and `WRIT_RECALL_MODULES` paths, the `WRIT_RECALL_TENANT` and
`WRIT_RECALL_PROJECT`, the independently selected `WRIT_RECALL_GENERATION`
and `WRIT_RECALL_MAX_STATE_BYTES`. Management reads go through the
installed Recall metadata reader. Visibility changes use the Recall
writer in the management process while the scoped steward grant is pinned.
See the [Recall lifecycle and authority](../../m8/README.md).

### Retrieve a committed memory operation

Use `writ-manage-local memory MANAGEMENT_DB CREDENTIAL_FILE` with the original
scoped steward request. Move its operation name to `action` and set
`operation` to `memory.receipt`. Keep the reviewed fields, confirmation,
idempotency key and `preview: false`. This reads the receipt for the archive
request retained in `archive.json`.

```sh
python3 -c 'import json,sys; r=json.load(sys.stdin); print(json.dumps(dict(r, action=r["operation"], operation="memory.receipt")))' < archive.json |
    writ-manage-local memory "$management_db" "$credential_file" --html
```

The current scoped steward grant and the original actor and operation
fingerprint must match. Capture and correction also verify their current
independent M7 evidence admission. The read opens the existing Recall
journal read-only. JSON and HTML show the operation identifier, committed
revision and fingerprint. An absent receipt and another subject's receipt
return the same refusal. The display contains no memory payload.

## Access review evidence

A human with the scoped Security auditor role can use
`writ-manage-local audit MANAGEMENT_DB CREDENTIAL_FILE` with operation
`identity.grant-history` and the usual tenant and project envelope.
The command reads the original grant addition and removal events inside
the same identity transaction that authorizes the export. Its page contains
up to 100 changes, with subject, role, sequence and Unix time. Subsequent
requests pass `next_after` as `after` and repeat the original `through`
sequence. A null `next_after` marks the end. Retaining these pages and their
SHA-256 commitments independently permits later comparison with the owner
catalog. The accountable reviewer records the review decision separately.

A reviewer can export the complete range as one owner-private JSONL file,
then verify it offline against the SHA-256 printed by the exporting process.
The exporter reauthorizes every page and publishes the archive only after the
last change at the chosen high-water mark. Retain the digest independently
of the archive. The exported stream contains grant changes for one scope.

```sh
python3 m9/access_review.py export "$private/grants.jsonl" --tenant "$tenant" --project "$project" \
  --management-db "$management_db" --credential "$credential_file"
python3 m9/access_review.py verify "$private/grants.jsonl" --tenant "$tenant" --project "$project" \
  --sha256 "$retained_digest"
```

The verifier returns the final sequence and event count. Pass that sequence
as `--through` when repeating an export after subsequent grant changes.

For recipient-encrypted evidence on Linux, use `export-encrypted` with the
same scope, management and credential arguments and a fresh output path.
Supply `--profile FILE --profile-sha256 PIN --recipient CERT --scratch DIR`.
The private JSON profile names contract `writ-encrypted-grant-history/1`,
literal `tenant` and `project`, positive integer `generation` and `max_bytes`,
and `recipient_sha256` over the exact RSA recipient certificate file.
The operator obtains the profile pin independently. Both scratch and output
directories must be operator-private. Scratch temporarily contains plaintext
and belongs on protected storage. The owner reauthenticates the auditor under
the current catalog lock when publishing the CMS AES-256-GCM envelope with
RSA-OAEP-SHA256 key transport.

Retain the returned history, ciphertext and profile commitments separately.
Use `verify-encrypted` with the profile, certificate, scratch and scope
arguments plus `--cipher-sha256 PIN --sha256 HISTORY_PIN --key PRIVATE_KEY`.
Use `verify-restored-encrypted` with the additional current credential,
recovered identity and recovered management arguments described below.
A new recipient generation creates a new profile commitment and envelope.
Preserve custody of prior decryption keys while their retained evidence is
required. Each generation verifies the underlying canonical grant history
against its original independent commitment.

During a restore drill, compare the recovered identity catalog's scoped
grant-change history with the checkpoint retained for that recovery point.
Configure `WRIT_MANAGEMENT_IDENTITY_DB` with the current management
authority and use its installed management executable. The recovered
identity catalog and management database are separate drill inputs.

```sh
python3 m9/access_review.py verify-restored "$archive" --sha256 "$retained_digest" \
  --tenant "$tenant" --project "$project" --management-db "$recovered_management_db" \
  --identity-db "$recovered_identity_db" --credential "$auditor_credential_file"
```

The installed management executable authenticates the current scoped Security
auditor before the local comparison. The verifier reads the recovered history
in a separate read-only snapshot, leaving live revocations free to commit
throughout the scan. It compares each scoped event, including the final head,
against the retained archive. At publication it pins the current authority
with a rollback-journal read transaction, authenticates again with a five-second
timeout, and writes the receipt without waiting for a full output pipe.
Revocations committed before the final check refuse disclosure. Recovered
credentials never authenticate the reader.

The receipt contains the scope, sequence, event count and digest. It counts
historical installation-admin changes whose v1 export did not record an
installation identity. For those events only the originally recorded fields
are verified. The coordinated restore drill still
requires the other authoritative stores, integrity checks and the
accountable operator's recovery measurements.

## Authorized Control Center read views

Append `--html` to a local `writ-manage-local memory` or `knowledge`
invocation to render its authorized response in the selected hybrid's shared
page template. The same `/manage/v1` request on standard input and the same
scoped Viewer credential apply. Accepted views are `memory.list`,
`memory.inspect`, `memory.graph`, `knowledge.browse`, `knowledge.search` and `knowledge.inspect`.
The graph links each returned relationship to its visible target within the
page. Native disclosures show source, revisions, consent, confidence and
retention. A missing score displays as “Unreported”. Retrieval inspection
displays the catalog and policy bindings, eligible candidates, allowed source
windows and abstention when provided. All source content is escaped.

The six steward operations also accept `--html` with `preview: true`.
Archive, restore, correction, schedule deletion, undo and final deletion
show the actual head and evidence bindings, the planned effect, and the
exact typed confirmation required by the normal management command.
Removal previews show the grace deadline, number of stored revisions and
number of incident relationships. Correction previews show the independently
admitted successor and renewed consent. A preview never commits the action.

The CLI writes HTML to standard output after a successful read. Refusals
return the existing error document and an unsuccessful exit status. An HTML
request for a mutation is rejected before dispatch. The comparison listener
continues to serve its configured workflows. Mounting the authorized views in
the human-facing service requires its admitted human management session
issuer, protected cookies, CSRF and Origin/Host enforcement from the
[management API contract](../../docs/control-center/management-api.md).

### Installation component logging

The credential owner provisions an explicit human installation-admin grant in
`installation_admins` for the exact installation, tenant and project.
New catalogs include this empty table. For an existing catalog the credential
owner applies `m6/management/src/installation_admins.sql` in a transaction.
Grant changes enter the scoped credential audit and retain the installation
identity at the corresponding audit sequence.

The installer creates the private SQLite settings file using
`src/installation_logging.sql` and provisions its one `logging_installation`
row with the installation ID, store generation, tenant and project. Set
`WRIT_INSTALLATION_SETTINGS_DB` to its absolute path and pin
`WRIT_INSTALLATION_ID` and `WRIT_INSTALLATION_SETTINGS_GENERATION` in the
service launcher. Settings requests use the same management credential file
and identity catalog as the other local management operations.

Pass requests on stdin to
`writ-manage-local settings <management.sqlite> <credential-file>`. This
request previews a change to the access-review component.

```json
{"version":"/manage/v1","scope":{"tenant":"tenant","project":"project"},"operation":"admin.logging.configure","installation":"site","component":"access-review","level":"info","sink":"local-journal","expected_revision":0,"preview":true}
```

Use `admin.logging.inspect` with the same scope, installation and component
to read the current version and security-audit head. The preview returns the
current and proposed settings and a digest bound to the reviewing subject,
scope, installation, generation and revision. Reads and previews support
`--html`. Apply with `preview:false`, the returned `preview_digest` and an
`idempotency_key`. Retry the original request to recover its exact receipt
after a restart. A later setting supersedes the prior version. The committed
versions, actors, timestamps and receipts form an immutable hash-linked
audit in the same transaction, independent of operational log level or sink.

The installed local command applies separate configuration to its knowledge,
Recall, access-review and settings components. `error` records refusals and
`info` additionally records completed commands. The service-owned sinks are
`stderr` and `local-journal`. Every event contains a fixed component, severity
and outcome. On append the local journal rotates at 1,024 records and drops
records older than 14 days. An operational sink failure preserves the
command result. A settings audit failure refuses the change.

Access-review pages that include installation-admin changes carry the
installation ID on each such event. The verified assignment roster tracks
that ID together with the subject and role, so revoking an administrator
for one installation preserves their grants for other installations.
Historical version-one pages and archives remain verifiable at their
original digests. A historical installation-admin event lacking its
installation identity cannot establish an exact installation roster.

### Management error help

Every `/manage/v1` error keeps its stable code and request pointer. Its
message explains the probable cause and recovery step and refers to the
matching anchor in `management-help.html`. The Linux delivery includes
the offline page under `m9/ui_assets/`. The hybrid shell serves it at
`/management-help.html`. To save the installed binary's complete offline
catalogue beside a saved response, run the following command.

```sh
writ-manage-local help > management-help.html
```

With `--html`, failures retain a nonzero exit status. The page includes
its own linked help topic and omits the requested tenant, project and
object from the error. JSON clients continue to receive the version-one
`code`, `message` and `pointer` fields.

### Source deletion and undo

The knowledge policy owner applies `source_deletion.sql` in one transaction
after the v3 lifecycle schema. Version 4 excludes scheduled sources from the
local policy reader, including subsequently registered windows for the same
source. Archive state and metadata remain separate. An undo within seven days
restores the pre-existing visibility rules.

The admitted hold, task, approval and step-up owners each expose a current
rollback-journal SQLite authority with `source_deletion_authority.sql`.
Configure the absolute `WRIT_SOURCE_{HOLD,TASK,APPROVAL,STEPUP}_DB` paths
and the corresponding `_OWNER` and `_GENERATION` pins in the launcher.
Each owner controls its own file and protects every ancestor directory.
Eligibility is an explicit current decision for the exact source, policy,
checkpoint and generation. The owners must serialize real hold and reference
changes in their respective files and drain readers before replacing a store
or changing its generation. An asynchronously refreshed export cannot serve
as that authority. Source management opens all veto stores read-only and
holds their read transactions through its source mutation.

Request `knowledge.source.schedule_delete` through `curate` with
`source_ref`, `expected_deletion_revision`, `idempotency_key` and
`preview:true`. The current scoped curator receives the review document,
statement digest and typed confirmation. The independent human authentication
owner verifies and displays the exact review, binds fresh human authentication
to its statement and records a unique proof at the current owner head. Apply
the same request with `preview:false`, `statement`, `confirmation` and
`proof_id`. At use the owner checks actual registered catalog copies, Recall
and Neo4j, all three veto authorities, the current session, prior revision and
five-minute freshness. Exact retries return the original audited receipt.
`knowledge.source.undo_delete` uses the same preview and confirmation
sequence under the current curator grant before the recorded undo deadline.
Undo needs no new deletion proof. Neither action creates a purge receipt.
The reviewed replacement commitments cover the selected and registered
checkpoints. Unregistered copies, promotion admission, backup/restore owners,
the independent decision archive, physical erasure and qualification retain
their own authority and reconciliation requirements.

### Installed policy, identity and browser access

Use `writ-manage-local policy <management-db> <credential>` for draft create,
edit, clone, get, history, validation, bounded simulation and comparison.
`--html` supports observations and previews. Mutations use the original
revision and replay semantics. The `identity` family exposes metadata for
the current credential. The `audit` family also renders authorized role history
with `--html`, including the pinned end sequence and page digest.

The selected hybrid can serve admitted browser sessions with
`python3 -I -B m9/browser_management.py --help`. Supply a local TLS certificate
valid for 127.0.0.1, its protected key, the credential and management catalogs,
the installed binary and UI assets, and the session issuer's absolute database
and identity/generation pins. The transport binds only 127.0.0.1. The admitted
login provider provisions a random 32-byte hex session cookie with the
`__Host-writ-session` name, Path=/, Secure, HttpOnly and SameSite=Strict
on the same origin, and records its SHA-256 digest in its rollback-journal
store using `browser_session.sql`. Each session binds one tenant/project,
a human account and a separate dedicated current management credential that
expires at or before the browser session deadline. Its private credential file
is named by the lowercase hex fingerprint in the launcher's credential
directory. Configure all locations and their ancestor directories under the
designated owners. Issuers serialize revocation against open read fences and
drain readers before replacing their database.

The root provides scoped forms for account, role history, audit, knowledge
and policy. Same-origin clients can send the ordinary management envelope
to `/manage/v1/<family>` with its CSRF token from the root form in
`X-Writ-CSRF`. Set Accept to text/html for an existing read or preview.
Every management command uses the same installed CLI and current credential
owner, with the issuer and identity read fences held through response.
The caller cannot select a store, executable, credential, or a different
scope. Production TLS provisioning, authenticated login and issuer admission,
supported restore and human acceptance stay with the designated deployment.

The deletion receipt includes its digest and predecessor. To reverify a
particular decision, retain its digest independently and invoke
`knowledge.source.deletion_audit` through `curate` as the scoped Security
Auditor. Supply `source`, `source_kind`, `deletion_revision` and
`receipt_digest`. The reader checks the recorded actor, source, original
statement, timing, scope and commitment without opening the source payload or
graph. The original statement binds the digest of the complete scoped
source-member list, per-checkpoint replacements and Recall/graph commitments.
A surviving deletion decision covers that curator action. A decision issued
by another owner still needs that owner's original referring audit evidence.

The source storage owner's `DurableCatalog::apply_source_erasure` takes the
exact original scope and pin, the independently approved replacement digest
and source origins. It acquires the existing catalog lock, rebuilds and
checks the selected replacement, atomically replaces the checkpoint, and
syncs its directory. An exact retry verifies the durable successor and
absence of the specified origins. The caller holds the deletion eligibility
and publication fences. The operation confers no permission to advance
the independent promotion pin or to destroy other media.

For a committed purge, `knowledge.source.erasure_readback` accepts the audit
fields above plus `purge_id`. The scoped auditor verifies that the scheduled
decision survived, the purge follows its undo deadline, the selected
successor matches publication, and every registered catalog has the exact
expected bytes. Read locks pin the catalogs while the verifier checks the
source membership commitment, absence of exclusive content and provenance,
the current authenticated graph, and review flags on all currently referring
Recall revisions. The response identifies the verified surfaces and decision
digest. It cannot attest replicas, backups, media or decisions outside those
owners. The independent custodian supplies the external media disposition.

The policy owner installs `source_purge.sql` after version 4. After the exact
seven-day deadline the scoped curator requests `knowledge.source.purge`
through `curate` with `source`, `source_kind`, the original deletion revision
and receipt digest, a unique `purge_id` and `preview:true`. The preview binds
the source, member digest, registered catalog identities, actor, original
decision, and custodian to a plan digest. The current hold, open task and
approval owners must authorize the original scoped pin at the time of use.

The designated custodian's separate rollback-journal store uses
`source_deletion_authority.sql` with role `media` and explicit
`WRIT_SOURCE_MEDIA_DB`, `_OWNER` and `_GENERATION` settings. Its
`source_media_approval` identifies the exact plan, current head, time interval
and retained evidence digest. It authorizes storage replacement and reports
disposition of copies and backups under its authority. Recheck actual coverage
before marking exterior copies resolved. The configuration has no default
authorization. The independent step-up issuer binds a fresh presentation to
the previewed statement. Submit the same fields with `preview:false`,
`statement`, `confirmation` and `proof_id`.

The job stores its reviewed plan and original membership before replacing a
checkpoint. Interrupted work resumes under current authorization. New imports
and reindexes in the scope wait for the job, and existing unfinished ones
must resolve before the job starts. A busy catalog lock refuses promptly.
The publisher independently admits the exact verified successor. A response
of `awaiting_publication` or `awaiting_media` keeps the job open. Only a
verified selection and a current full media disposition release the scoped
purge receipt to Recall. After the Recall and graph owners consume the
receipt, an auditor can run the readback above. A later retry with a renewed
session or changed eligibility head requires a new preview and fresh proof.

The separately administered decision archive also uses
`source_deletion_authority.sql`, with role `archive` and the pinned
`WRIT_SOURCE_ARCHIVE_DB`, `WRIT_SOURCE_ARCHIVE_OWNER` and
`WRIT_SOURCE_ARCHIVE_GENERATION`. The custodian supplies the complete
scoped original decision-evidence journal, its current sequence and chain
head, and the digest of its retained coverage evidence. Each original v2
`decision.evidence` event binds the project and decision ID to its
`source_evidence` entries, each containing the original source reference
and evidence digest. The canonical genesis commits to the scope, owner,
generation and `writ-source-decision-archive/1` contract. Each subsequent
event commits to its predecessor and its own canonical contents.

Preparation verifies every original event and records the chain head, the
number of referring decisions, and a commitment to their exact retained
bytes. Retry and auditor readback verify that prefix and the current journal.
Removal, substitution or a gap refuses verification. The archive owner's
read transaction fences the journal through the irreversible operation.
An historical receipt without this baseline returns a null
`decision_archive` on readback. Resuming an interrupted older job that lacks
a verified pre-erasure baseline requires independently retained original
evidence. The operator must obtain coverage for the actual production
decision journal and all storage outside the registered owners.

The installed `contracts` family serves the source-owned release schema
catalogue, version/field inspection, bounded custom-schema validation and
validation of examples against the exact core contract version. Its views
include JSON-pointer diagnostics. A launcher can provision an absolute
`WRIT_CONTRACT_PYTHON` with the reviewed jsonschema 4.23.0 runtime. The
embedded validator uses isolated Python, clears inherited environment, checks
that dependency version and restricts schema references to its local catalog.
Inspection works directly from the compiled source schemas. Missing validator
configuration or a mismatched environment refuses validation.

The scoped browser groups the installed account, audit, draft policy,
contract, knowledge, memory and installation logging workflows. Draft
create/edit/clone, logging changes and source schedule/undo/purge have
review and confirmation forms. Confirmation binds the exact reviewed body,
scope, operation and expiry to that browser session. Source destruction
requires the owner-provided statement, typed confirmation and fresh proof,
and the CLI rechecks the current grant before every mutation.

Successful entity and filtered observations in the browser include a scoped
breadcrumb with a shareable URL. Opening the link authenticates the current
browser session, checks its exact tenant/project and repeats the installed
owner read. Change confirmations and submitted example/schema documents use
POST. The gateway omits request URLs from its access log.

Use `control.search` through the installed `search` family or its browser
form to search visible audit identifiers and categories, draft IDs, release
contract IDs, admitted source identifiers and titles, consent-visible memory
IDs, scoped management account assignments and observed adapter registrations.
A result identifies its data class. Each class reuses its owning read
permission. Only Security Auditors search other scoped accounts. A missing or
unavailable source is reported as unavailable. Search returns at most 50
hits per class and signals additional matches.

The CC-G01 reference exercise used the installed debug-profile
`writ-manage-local search` process on Linux 7.0.14 x86_64, AMD EPYC,
CPython 3.14.10 and the pinned Rust 1.99 toolchain. The scoped stores held
100,000 decision audit records, 10,000 individually published sources in
one active 10,000-entry M7 generation, 50,000 separately consented Recall
memories, a policy draft, release contracts, an observed adapter and an
auditor account. Memory IDs and consents were distinct. The reference
memories shared one payload and evidence origin. A neighboring project
held a separate marker record.

Five consecutive rounds each queried `event-99999`, `reference-draft`,
`action-request`, `source-09999`, `memory-49999`, `adapter`, `reader`
and `e`. The last term returned matches in all seven classes in a single
response. Every group was available in every response. Searching for the
neighbor's marker returned no matches, and a request scoped to the
neighbor was denied. Wall time included process startup, authorization,
all owner reads, and reply. Across 40 queries the nearest-rank p95 was
0.954053 seconds, median 0.696047 seconds and maximum 1.312226 seconds.
The original p95 gate is below one second. Large versioned Recall
lifecycle images still use the full owner decoder. Their latency was not
measured in this reference exercise.

The optional observational owner maintains `operations_catalog.sql` in its
private rollback-journal store. Configure the absolute `WRIT_OPERATIONS_DB`
and its pinned `WRIT_OPERATIONS_OWNER` and `WRIT_OPERATIONS_GENERATION`.
The owner updates scoped adapter registrations from actual installations
with a bounded validity interval and retained observation digest.
`control.health` in the `operations` family displays the kernel, broker,
adapter, index and graph observations. A missing measurement or one older
than twice the sampling interval displays UNKNOWN. A measured failure
displays the owner's UNAVAILABLE state. This metadata grants no execution
authority and makes no host coverage or governance claim.

### Approval inbox and step-up

The installed `writ-manage-local approvals MANAGEMENT_DB CREDENTIAL_FILE`
accepts a `/manage/v1` request with `operation: "approval.channel"` and
the viewer's tenant and project. The management browser exposes the same
operation under Approvals. Both return the public sign-in address of the
separate M4 owner. The independently configured operations catalog must
contain a current scoped admission for the continuously held approval
socket. Set `WRIT_APPROVAL_SERVICE_CONFIG` to the service owner's absolute
configuration and `WRIT_APPROVAL_SERVICE_DIGEST` to its pinned SHA-256.
The admission covers that exact configuration. Supplied URLs, credentials,
request IDs and verdicts have no place in the handoff request.

On a local desktop, append `--open` to the CLI command to open the admitted login page in the user’s browser. The command receives the same scoped request on standard input. After signing in at the approval origin, open Approval inbox. The ledger
checks the authenticated read session, active credential and current scoped
approver permission on every page. Each row opens the stored context and
its displayed fingerprint. Approve, deny and revoke each use the existing
operation-bound WebAuthn ceremony. Management receives no passkey assertion,
approval cookie or executable grant. A headless client can discover the
current channel; completing a local WebAuthn ceremony requires the approval
origin and its enrolled authenticator. Production admission and browser
and physical-authenticator qualification retain their original gates.

### Local projects, accounts and approval settings

The management credential owner applies `m6/management/src/local_administration.sql`
in a transaction after the existing identity, installation-admin, knowledge-operator,
memory-steward and curator migrations. The owner inserts one
`local_admin_installation(1, installation, generation, tenant)` binding. That
insertion adopts existing scoped projects and local directory entries. Only a
current human with the exact installation, tenant and project grant can administer
that project, including creating its initial metadata. A tenant can have many
projects. Renaming updates the display name and preserves the stable project ID.

Run the following process under the independent credential owner's OS identity.
Protect the database and the socket directory against replacement. Use a
traversable owner-controlled socket directory and the client group for a separate
management UID. Keep the credential database read-only for management clients.

```sh
python3 -I m9/installation_admin.py --identity-db "$IDENTITY_DB" --socket "$OWNER_SOCKET" \
  --installation "$SITE" --generation "$GENERATION" --client-uid "$MANAGEMENT_UID" \
  --client-group "$MANAGEMENT_GID" \
  --stepup "$STEPUP_DB" "$STEPUP_OWNER" "$STEPUP_GENERATION" \
  --archive "$ARCHIVE_DB" "$ARCHIVE_OWNER" "$ARCHIVE_GENERATION"
```

Configure `WRIT_ADMIN_OWNER_SOCKET`, `WRIT_ADMIN_OWNER_UID` and
`WRIT_MANAGEMENT_IDENTITY_DB` for the installed browser and CLI. The client
checks the live socket peer UID and the owner checks the client UID and
identity catalog device/inode. Use the **Projects and accounts** browser forms
or send a `/manage/v1` envelope to
`writ-manage-local administration MANAGEMENT_DB CREDENTIAL_FILE`. Each request
carries the exact scope and installation. Start with `admin.project.inspect`
to get the current revision. A mutation preview includes the expected revision,
idempotency key, current and proposed states, full statement and confirmation
digest. Apply sends the same request with `preview: false` and that digest in
`confirmation`. Exact retries recover the committed receipt. Use
`admin.change.history` with an `after` revision to inspect the scoped audit.

Create a local account or add a preexisting tenant directory member to the
project. New accounts have no credential or permissions. The credential issuer
owns issuance and global offboarding. Scoped disable removes ordinary project
roles and fences subsequent access. Enablement requires new role assignments.
Approver enrollment, assignment and revocation use the M4 operator session.
The **Approval settings** page in that channel shows the actual user-verification
policy and challenge, request, grant and session lifetimes.

Role changes, enable/disable and archive require a fresh independent operation-bound
human verification. Archive additionally requires the runtime owner to have
durably fenced all governed uses, including acceptance at use time. Each
designated owner maintains its own private rollback-journal database following
`m9/administration_authority.sql`. It verifies the exact preview statement,
records the digest at its current head, and orders revocation and rebinding
against active readers. Step-up evidence expires within five minutes of actual
authentication. The credential owner pins each configured source through the
audit and state commit. Absent evidence refuses the change. Choosing or deploying
those authorities is an installation responsibility. The **Projects and accounts** form at `/administration` remains available to a
current project installation admin after archive. A disabled credential or
scoped account loses that access.

Apply `m6/management/src/project_dispositions.sql` on the credential owner.
The installation admin can review the policy owner's complete project roster,
each data owner's current disposition, legal holds, references and eligibility
dates with `admin.project.deletion_impact`. Configure the private retention
database using `--retention OWNER_DB IDENTITY GENERATION` and repeat
`--disposition OWNER_DB IDENTITY GENERATION` for each independent data owner.
Each owner uses `m9/project_disposition.sql` in its own rollback-journal
database. The policy owner vouches for the completeness of the actual
installation's roster. A data owner publishes only its own verified result
under that scoped policy digest and head. The archive owner must maintain the
runtime fence across all governed uses and the step-up owner must verify the
exact deletion statement. Check live retention policy, scoped coverages and
actual receipts before supplying any of these admissions.

`admin.project.delete` previews an archived project after all required owners
clear it. Enter `delete TENANT/PROJECT` at confirmation. A missing owner, hold,
open reference, pending retention, unverified erasure or missing surviving audit
refuses deletion. The credential owner retires the directory entry, removes
ordinary scoped grants and accounts and retains a permanent tombstone and
decision audit. Global identities, other projects and independently retained
security audit survive. Knowledge, memory and backup/media disposition must
already be confirmed by their actual owners.

### Scoped integration configuration

The credential owner grants `integration-admin` through the step-up role-change
flow. Use a separate installer OS identity and socket to serve configuration.
Run `installation_admin.py` with its usual identity, socket, installation,
generation and client UID arguments and `--integration-catalog CONFIG_DB`.
It reads the credential database and writes the installer's own private catalog.
The installer initializes that catalog with `m9/integration_configuration.sql`
and binds each named integration, scope, destination and expected initial
SHA-256 digest (or `absent`). Only the installer admits digest-addressed
candidates and source paths. Use the complete reviewed Claude Code settings
file (including the generated advisory registration and all existing required
settings), a release-reviewed generic host command with its compiled J-2
binding, or a pack envelope destined for Publisher staging. Bind the staging
directory separately from any live pack selection. Codex and other host
profiles require their own admitted adapter and registration.

Configure `WRIT_INTEGRATION_OWNER_SOCKET` and `WRIT_INTEGRATION_OWNER_UID` in
both management clients. Open **Integrations**, or use
`writ-manage-local integrations MANAGEMENT_DB CREDENTIAL_FILE`. Inspect
`integration.inspect` with the installation and integration name to select an
admitted digest. Preview `integration.select` with that digest, expected
revision and idempotency key, then apply the reviewed confirmation. The owner
appends the selection before delivery, verifies the artifact and destination,
atomically installs the bytes, syncs the directory and records delivery. Retry
the exact change after an interruption. Inspection distinguishes the selected
revision, latest durable delivery and current file observation. An unexpected
destination change or altered candidate blocks delivery.

Pack verification, inspection, history and intent preview use the scoped D-059
owner. Live install, enable, disable and upgrade still require the existing
Publisher grant, signed pack envelope and fresh lifecycle-specific human
presentation. Staging a pack configuration never grants capabilities or activates it.

### Measurement windows and current warnings

Install `operations_observations.sql` in the designated installation
observation store. A scoped viewer can call `control.metrics` through
`operations` with `window` set to `1h`, `24h` or `7d`. The server
reports sampled decisions per minute, the failed fraction of observed
operations, nearest-rank decision p95 for the original timed decisions,
broker outcomes and resource sample count and peak resident/disk bytes.
The CLI reports rates in thousandths per minute and basis points. The
browser displays rates as decimals. Missing measurements remain explicit.

Run `collect_operations.py --help` as the installation observation owner.
The `audit` command reads the original scoped audit read model, consumes
up to 500 consecutive records per invocation and pins the last record
across retries. Run until `more` is false to publish the current
unresolved attempt set. Reconciliation of a recorded attempt clears its
warning. A decision contributes latency only if the source carries its
measured `duration_us`. The `knowledge` command reads the knowledge
owner's actual indexed-job and freshness view. For both commands the
owner designates the authorized subject and end of the observation's
validity. The `resources` command samples an installation-selected Linux
PID and verifies its original start ticks before and after measuring the
assigned data directory. This collector expires only diagnostic samples
outside the original seven-day window in the selected scope.

`control.warnings` reads current per-subject observations for pending
approvals, expiring keys, stale indexes, UNKNOWN effects and unverified
integrations. A missing or expired source displays unavailable. Counts
link to the scoped filtered view. Its opaque snapshot binds the
continuation, with up to 50 references per page. Knowledge drilldowns
require current curator access. Key warnings require current administrator
access to that specific installation. The designated approval observer
supplies a count only. Its link opens the separately admitted original
approval service, which authenticates the actual human at its own origin.
Only the key custodian supplies key-expiry reports. Only the host evidence
owner supplies integration coverage. No observation grants permission or
qualifies an adapter.

### Scoped contract authoring

Set `WRIT_CUSTOM_CONTRACT_DB` to the existing D-058 registry provisioned
by the contract owner for its tenant and project. The installed contracts
API and browser can browse core and scoped versions, display current
dependency data and immutable history, validate examples and schemas,
preview compatibility and recover the authenticated actor's receipts.
Current incomplete dependency coverage is displayed explicitly.

A scoped policy author sends `contracts.create` with `contract_id`,
`contract_version`, `schema`, `expected_revision`, `idempotency_key`
and `preview:true`. The owner checks the namespace, current version and
bounded schema profile through a read-only transaction. Submitting the
same fields with `preview:false` commits an immutable draft and its audit
receipt together. Browser confirmation binds those fields to the current
session; the authority rechecks the actor at commit. Core contracts remain
source-owned. The independent publisher retains its D-058 ceremony for
publication, deprecation and retirement.

### Broker key metadata and custody

The local `keys` family lists only IDs that the J-3 key custodian has
dedicated to the current installation, tenant and project. Use the Keys
forms, or call `writ keys MANAGEMENT_DB CREDENTIAL_FILE` with
`keys.list`, `keys.rotate` or `keys.revoke`. Each request carries the
current scope and `installation`. Listing accepts an optional `after`
key ID. A change names a `key_id`, `idempotency_key` and `preview`.
Rotation also names `successor_key_id`. Apply the reviewed change with
`preview=false` and the returned `confirmation` digest. The readback
includes the exact broker key ID, purpose, material fingerprint, validity
window and status. Creation and last-use times come only from the custodian's
recorded observations. Unrecorded historical times return null.

The key custodian applies `m9/key_custody.sql` in its own private SQLite
catalog. Bind `key_installation` to the installation/generation, actual
ledger ID, broker socket, OS peer UID and current policy revision. Assign
only exclusive key IDs to scopes in `key_assignment`. Retain the approved
overlap for each purpose, covering the longest object lifetime. The permit
owner enforces its 30-second lifetime independently. The custodian runs:

    python3 -E -s -S -B m9/key_custody.py --identity-db IDENTITY --catalog CUSTODY \
      --socket OWNER_SOCKET --installation SITE --generation GENERATION --client-uid MANAGEMENT_UID \
      --client-group MANAGEMENT_GID --stepup STEPUP_DB STEPUP_OWNER STEPUP_GENERATION

The management client uses `WRIT_KEY_OWNER_SOCKET` and
`WRIT_KEY_OWNER_UID`. Only the separate custodian needs existing access
to `admin.sock`; management needs neither that socket nor the key files.
The current scoped human installation-admin grant, live issuer step-up
and a current, exact, short-lived `key_release` decision from the
custodian must agree. The custodian stages J-3 files in its protected
directory. `keys.reload` reads precisely the named successor file and
checks its fingerprint, validity, overlap, material registration and
revocation before making it available. Prepared material remains available
only to the broker. Existing permits can use the previous key until it
expires or is explicitly revoked. Host adapters with a pinned ingress key
require their existing host owner to change their binding. Check the
actual dependent's use before authorizing revocation. The J-3 source
retains already issued material references through in-flight operations,
within its configured in-memory key bound; ordinary planned service
restart can reclaim retired slots.

The owner records the intent before native dispatch. An exact retry
reauthenticates, resumes an uncertain dispatch or returns its recorded
outcome. Revocation returns its original broker-ledger sequence. A custom
or enterprise external KMS requires its own admitted custodian.

### Audit exports, adapter coverage and diagnostics

Use the `audit` command family or `POST /manage/v1/audit` with
`audit.export` and the scoped Security Auditor role. Select the existing
audit source at installation. Supply an exclusive `after`, an inclusive
`through` at or before the current scoped head, and optional audit search
filters. Split large exports into bounded ranges. Retain the returned
`commitment` independently of the archive. Verify a copy offline with
`writ verify-audit COMMITMENT < archive.json`, or send both fields to the
scoped `audit.verify` operation. The digest binds the source range, filters,
order and projected records. Independent audit signatures and custody remain
with their designated owners.

The installation observer can ingest a byte-pinned M5b host-coverage file
with `collect_operations.py … coverage --adapter ID --source ABSOLUTE_FILE
--source-digest SHA256 --valid-until UNIX_TIME`. Use `integration.coverage`
in the `operations` family with `adapter`; continue with the returned
`next` as `after` and the `observation_digest` as `snapshot`. Each entry
shows the host event, observed interception and evidence kind. Fixture
evidence is labeled UNVERIFIED. `control.diagnostics` in the same family
lets an Operator export only the fixed component names and health states.

### Bootstrap the first local management administrator

Run `writ bootstrap-admin IDENTITY_DB CREDENTIAL_FILE --preview` as the
operating-system owner of the installation's private credential catalog.
Supply the installed identity binding and the intended project on standard
input. For example:

```json
{"installation":"site","generation":"local","scope":{"tenant":"example","project":"docs"}}
```

The account must already be an active human admitted by the actual management
credential owner in the selected project. The owner checks the protected
catalog directory and file, exact installation and generation, current
credential lifetime, project state and retained administration grant history.
The preview returns the specific subject and confirmation digest. Add
`confirmation` to the same request and use `--apply` to commit. The first
grant and its linked historical receipt commit atomically. Exact retries
recover that receipt. Concurrent candidates cannot both acquire the grant,
and revoking the first grant does not reopen bootstrap.

The human signs in to Overview using the installation's admitted management
session issuer. The stopped `writ-serviced --bootstrap-admin` command
continues to enroll the separate M4 operator and revoker.

The `packs` CLI family and `POST /manage/v1/packs` expose `packs.inspect`
and `packs.history` for an existing D-059 registry selected by the trusted
launcher. Set `WRIT_PACK_REGISTRY_DB` to its absolute database path and
`WRIT_PACK_REGISTRY_ID` to its independently retained registry identity.
Both operations accept `pack_id`; inspection also requires `pack_version`.
Responses show recorded installation state. Current publisher verification
requires the original D-059 publisher guard and the pinned evaluator ledger.

The installed browser exercise emits a ten-group JSON report to stdout.
Only successful native CLI and authenticated TLS results compared in that
run count as matched. `WRIT_REQUIRE_ESSENTIAL_PARITY=1` additionally fails
on outstanding operations. The report names the publication, approval and
recovery owners needed for positive evidence.

### Import a source in the browser

Use **Import or refresh document** or **Import or refresh repository** in
Knowledge administration. Select the local document or directory and enter
the source name and version. For a refresh, include the admitted predecessor
reference. The browser submits the selected bytes. The server never opens
a source path supplied by the browser.

Review shows the supported file count, byte count, skipped entries and job
link. Select the same files to confirm. The session-bound review pins their
relative paths and full digests. Progress streams as the original import owner
accepts files. The same scoped session and credential must still be current
for every chunk. The job link shows durable progress and staging results.
After interruption, resubmitting the reviewed files under current authority
recovers the job through the original idempotency keys. Index publication and
any use by retrieval still require the independent publication owner.

For one joined conventional run, create a fresh private scratch directory
and set `WRIT_TEST_PARITY_RESULTS` to it for the native `memory_lifecycle`,
authenticated Neo4j `memory_graph`, J-3 `test_key_custody.py`, then
`test_browser_management.py` exercises. The first three compare successful
owner calls and their authenticated HTTPS replays. The final report consumes
their results only when the public CLI binary digest matches.

### Pending schema and data migration preview

The offline release receiver prepares the report with
`distribution_provenance.py migration-preview` using the proposed archive's
normal signed staging inputs, target, expected current package and generation.
Supply `--current-files FILES --current-archive ARCHIVE --tenant TENANT --project PROJECT`.
Both archives and staged trees must match their inventories. The receiver holds
the image-selection lock during verification and identifies added, changed and
withdrawn SQL files. A reviewed legacy export can be included with
`--data-export EXPORT COMMIT SHA256`. The original scoped migration planner
computes record dispositions and relationship counts without exporting payloads.

Save the receiver's output. Configure the installation admin owner with
`--migration-review TENANT PROJECT REPORT SHA256 IMAGE_SELECTION`, where
`IMAGE_SELECTION` resolves to the receiver's current image-selection.json and
the digest is the independently admitted report digest. Expose this metadata
read-only to the credential owner. A copied selection file cannot track cutover.
The scoped installation administrator can open **Inspect pending migrations and
rollback image** or request `admin.migration.inspect` with `installation`
through the administration CLI or API. A changed selection invalidates the
preview. The rollback digest identifies the exact verified software archive.
Data restoration, execution of schema statements and production cutover each
retain their existing owner. The preview describes a proposed change to this
installation and records no live database application result.

Knowledge administration also offers **Cancel a document or repository import**,
**Cancel a source refresh**, and **Record conflicting chunks** or **Resolve a recorded
conflict** against the same scoped owner used by the headless operations. Review a
cancellation and enter the affected job ID before applying it. Audit search filters
are available for bounded exports. Paste an archive and its independently retained
commitment in **Verify a scoped audit export** to check it through the auditor's API.

### Security posture (CC-AD09)

For the same scoped installation administrator, `writ operations` and
`POST /manage/v1/operations` accept `control.posture` with the required
`installation` field. The Security posture screen in Operations displays
the selected enforcement profile, references to unverified items, public key
IDs and expiry times, and references to open risk acceptances. The selected
profile describes configuration. Live enforcement qualification and decisions
on risk remain with their respective owners.

The pinned installation observer publishes an advisory snapshot with its
existing installed `collect_operations.py` entry point. Apply the additive
`operations_observations.sql` schema to that observer first. Older catalogs
return unavailable fields. The observer operator obtains the scoped key
metadata from the key custodian, current unverified references and profile
from the installation, and current acceptance references from the risk
owner. Pin the resulting observation through the existing local acquisition
channel. The observer command binds the artifact to the installation, tenant
and project. No management request can set these observations.

```sh
python3 collect_operations.py --observer "$observer_db" --owner "$observer_owner" \
  --generation "$generation" --tenant "$tenant" --project "$project" \
  posture --installation "$installation" --source "$absolute_observation_path" \
  --source-digest "$observation_sha256"
```

The UTF-8 JSON object uses `contract=writ-security-posture-observation/1`
and exact `tenant`, `project`, `installation`, `observed_at` and `valid_until`
fields (Unix seconds). `selected_profile` accepts `broker-enforced` or
`hook-integrated/advisory`. `unverified_items` and `open_risk_acceptances`
contain scoped identifier or digest references. Each `key_expiry` entry
contains only `key_id` and the UTC `expires` timestamp.
Each of these four fields may be null when its source is unavailable.
An empty list records a complete current observation with zero entries.
Expired or missing observations produce nulls. Validated snapshots replace
the prior complete snapshot atomically. Follow the returned `next_offset`
with the same `source_digest` as `snapshot` to read additional entries.

### Scheduled local capture and restore drill readback

The native Linux recipient includes `m12/migration-fixtures/scheduled_backup.py`.
The existing stopped-owner capture performs encryption, source locking and
consistency checks for each scheduled run. The capture account needs the
approved source access and public recipient certificate. A user timer can
invoke the command through its own systemd manager. Run the following under
that separately admitted OS account after its operator selects the schedule.

In a private JSON configuration file (`0600`), set `contract` to
`writ-local-backup-schedule/1` and `period` to `hourly` or `daily` (UTC).
Provide absolute `directory` and `scratch` paths to existing private directories,
the `profile` path and its independently retained `profile_sha256`, the public
`recipient` certificate path and the `ledger`, `effects` and `snapshots` database
paths. Add the `recall` path for the four-owner profile. The nine-member profile
also needs `catalog`, `management`, `identity`, `knowledge_policy` and
`publication_registry`. Select the same genuine profile and current commitments
required by the on-demand capture. A stale profile or active source writer
makes capture fail.

Generate the two user unit files under the same basename, for example
`writ-backup.service` and `writ-backup.timer`, from the installed program:

```sh
/usr/bin/python3 -E -s -S -B "$SCHEDULE_PROGRAM" service "$PRIVATE_CONFIG" > writ-backup.service
/usr/bin/python3 -E -s -S -B "$SCHEDULE_PROGRAM" timer "$PRIVATE_CONFIG" > writ-backup.timer
```

The generated service invokes only the installed capture entry point. Timer
installation and activation use the deployment’s service manager and backup
account. The same `capture "$PRIVATE_CONFIG"` invocation works with an existing
scheduler under that account. A persistent timer catches up once after
downtime. It records one actual capture in the current UTC period. The receipt
includes its start time. Periods with no capture retain gaps.

Under the configured archive directory, each completed period contains
`archive.cms` and `receipt.json`. A repeat verifies the recorded configuration,
profile and ciphertext before returning the receipt. A competing invocation
refuses. Failed captures publish no completed period. Retain the archive and
profile commitments independently. The deployment owns retention and any
maintenance window needed to stop writers.

For a historical restore drill with the full local control profile, retain the
successful `recover_local_stores.py restore` output and its SHA-256. The
Security auditor passes `--stage-receipt STAGE_RESULT STAGE_RESULT_SHA256`
to `access_review.py verify-restored` or `verify-restored-encrypted`, alongside
the recovered identity database and the independently pinned grant history.
The verifier checks the logical identity database commitment from the scoped
stage while comparing the grant history inside the same read transaction.
Retain its successful report and independently pin its bytes.

Supply `--recovery-review TENANT PROJECT DRILL_RECEIPT SHA256` to the
installation administration owner. A scoped Installation admin can now open
**Inspect verified restore drill** or call `admin.recovery.inspect` with the
installation binding through the public administration CLI or API. The result
identifies the encrypted archive, stage receipt, history commitment and last
verified grant sequence. It describes the recorded recovery point. Restore
activation and verification of other audit sources retain their original
authorities.

### Installed screen acceptance

The management gateway groups the scoped tasks under Overview, Activity & Audit,
Rules & Policies, Knowledge & Memory, Integrations, and Administration. The ten
guided workflows link to the corresponding native forms. The first-run,
approval, publication and recovery steps name the owning operator where a
separate ceremony is required. The Overview reads component status and last
observation times through the same authorized operation as the CLI.

Run the joined TLS browser and paired owner exercises against the selected
management build. Set `WRIT_TEST_SCREEN_DIR` to a fresh private directory for
the paired owner read, review and receipt pages. The key, project, source and
memory exercises use disposable identities. Run the screen check before
disposing of these temporary files.

```sh
python3 -B m9/check_management_screens.py "$AXE_ARCHIVE" \
  --integrity "$AXE_INTEGRITY" --owner-screens "$WRIT_TEST_SCREEN_DIR"
```

Use the authenticated axe-core 4.11.0 archive and independently retained
integrity value. Supply the same `WRIT_TEST_MANAGEMENT`, contract-validator
environment and optional native delivery root as the joined browser test.
The check renders actual HTTPS responses, opens disclosures, checks target
widths, scans both themes and exercises keyboard navigation from the overview.
Its exit status includes missing positive result pages for registered tasks.
The JSON records incomplete accessibility rules for human examination.
Independent keyboard and screen-reader walkthroughs and the moderated study
remain separate acceptance requirements.

## Signed policy and waiver owners

The `policy` command accepts signed publication history, lifecycle inspection and draft comparison with the selected publication. For a stopped registry, set `WRIT_POLICY_PUBLICATION_DB` and `WRIT_POLICY_INSPECTION_TRUST` to absolute paths and `WRIT_POLICY_INSPECTION_TRUST_DIGEST` to the SHA-256 digest of the exact trust-file bytes (including the `sha256:` prefix). The bounded inspection handle acquires the registry ownership lock. Recorded comparisons also require the existing `WRIT_MANAGEMENT_TRANSITIONS` capture.

The trust document carries `version: writ-policy-inspection-trust/1`, the exact tenant/project `scope`, and a `keys` array. Each public key record has `key_id`, `purpose` (`authorization` or `acceptance`), `public_key_hex` (32 bytes), UTC `not_before` and `expires_at`, and boolean `revoked`. Update the trusted digest together with the records on key changes. Simulation verifies the signed pair and compiler proof. Enforcement labels require separate evidence from an admitted owner.

For a live registry, configure `WRIT_POLICY_OWNER_SOCKET` and `WRIT_POLICY_OWNER_UID` on the management launcher. The CLI forwards policy lifecycle operations as JSON to that owner after credential and operation preflight. The configured owner handles previews, publication, rollback and retirement using its existing management-source fence, current publisher ceremony and signed registry. A missing or failed owner refuses the operation.

The `waivers` command accepts the existing M6 waiver request, begin, finish, inspect, validate and recovery envelopes. Set `WRIT_WAIVER_OWNER_SOCKET` and `WRIT_WAIVER_OWNER_UID` for live operations. Historical inspection also supports read-only access to `WRIT_WAIVER_LEDGER` with the expected `WRIT_WAIVER_LEDGER_ID`. It checks the exact governed schema, ledger identity, request scope and audited receipt in one snapshot.

The serving process uses `governed_owner::Owner::Publication` or `governed_owner::WaiverOwner::serve_connection` on an accepted Unix stream. It selects the management client UID, identity catalog and draft store. The handler checks the peer UID and catalog device/inode, bounds the credential and request, authenticates scoped management access again and dispatches to the owner. The owner provisions the governed ledger, current human approval channel, signer trust, workflow authorization, immutable artifact verifier and keyed ingress independently. The keyed adapter reads a bounded JSON envelope with exactly `request` and `seal` from its configured spool. The filename/transition reference is the 64-character lowercase SHA-256 of those file bytes. Its scoped principal must match the management requester. Protected deployment and standalone owner provisioning remain separate.


To create a new, empty waiver ledger at the service configuration’s ledger path,
run `writ-serviced --init --governed-waivers --config PATH` as the configured
service identity. This creates only the ledger and refuses an existing file.
The immutable artifact store and trusted channels are provisioned by their owners.

The stopped governed waiver owner can enroll its first administrator using
`writ-serviced --bootstrap-admin --governed-waivers --config PATH`.
The service configuration selects the provisioned waiver ledger, approval
channel, subject issuer and loopback RP origin. The operator uses the existing
private maintenance channel and returns the WebAuthn registration response.
For an interrupted acknowledgment, use `--bootstrap-status --governed-waivers`
with the same configuration and subject to read the historical audit sequence.
Both operations require exclusive ownership and the exact governed waiver
schema. [Maintenance protocol](../../m5/authenticator-trials/README.md#first-administrator-on-the-stopped-ledger)

## Evaluator registry

The `evaluators` command and JSON API accept the existing scoped M6 evaluator
operations. For `evaluator_inspect` and `evaluator_recover`, set
`WRIT_EVALUATOR_LEDGER` to the service ledger's absolute path and
`WRIT_EVALUATOR_LEDGER_ID` to its retained identity. The reader verifies
the production schema and identity in the SQLite snapshot used for history
or the caller's correlated receipt. A serving writer retains its owner lock.

For publisher previews, publish and revoke, configure
`WRIT_EVALUATOR_OWNER_SOCKET` and `WRIT_EVALUATOR_OWNER_UID` and serve the
existing `ManagedEvaluator` through `governed_owner::Owner::Evaluators`.
When configured, this socket handles every evaluator operation. Publication
requires the owner's current human publisher ceremony, implementation and
command bindings, and runner key source.


## Live contract and pack owners

Configure `WRIT_CONTRACT_OWNER_SOCKET` and `WRIT_CONTRACT_OWNER_UID` for
the `contracts` command, or `WRIT_PACK_OWNER_SOCKET` and
`WRIT_PACK_OWNER_UID` for `packs`. The CLI and JSON API send every
operation in the selected family to that peer. Advisory HTML uses the
same scoped owner result and checks the pinned credential through rendering.
A failed configured peer refuses the request. With no socket selected, the
existing local contract authoring and pack inspection modes are available.

The contract owner serves its scoped registry through
`governed_owner::Owner::Contracts`. For a new shared contract and pack
registry, provision `ContractRegistry::create_service_pack_owner` with its
pack namespace, validator, contract publisher authority and the evaluator
owner's `SqliteLedger::pack_evaluators()` capability. This constructor
requires separate authors and publishers. The installed management path
refuses self-publication acknowledgments.

To serve `packs.run`, attach the configured scoped M7 reader with `PackRegistry::with_knowledge`. The same owner serves `packs.result` for historical readback. [Run contract and receipt](../../m11/README.md#governed-owner-integration)

Use `PackRegistry::new_service` and `governed_owner::Owner::Packs` with
that capability, the implementation, command and runner-key bindings,
and the pack signing and human publisher authorities. The evaluator owner
holds its epoch-checked SQLite transaction through the pack commit. The
pack component can read evaluator entries, ledger identity and revocation
state through the typed snapshot. The contract store binds the selected
evaluator ledger's identity. Historical and disabled-pack operations follow
the existing D-059 dependency rules.
