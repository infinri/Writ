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

Set `WRIT_MANAGEMENT_IDENTITY_DB` to the absolute path of the current
management identity catalog. Knowledge and memory reads require a human
management Viewer in the requested tenant and project. The service holds
the credential and grant through the operation and checks expiry again
before returning an observation.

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
