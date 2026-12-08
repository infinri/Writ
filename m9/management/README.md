# Local knowledge and Recall management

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

Search returns ranked advisory text, digests and matched-term counts.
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
same scoped retrieval engine; its advanced detail shows matched-term scores.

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
Pending jobs and uploads, unregistered historical directories, backup copies
and separate embedding stores require independent accounting. Hard deletion
remains open under CC-K05. Its owner must obtain fresh human step-up bound to
the source and destructive intent, authoritative legal-hold and open
task/approval references, and a complete inventory of stores. The owner must
enforce the seven-day grace period and undo, reconcile actual erasure of
content and derivatives and the treatment of dependent memories, and
preserve referring decision audit records before issuing a purge receipt.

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
