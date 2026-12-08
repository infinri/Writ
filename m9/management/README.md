# Local knowledge and Recall management

Build with `cargo build --locked --manifest-path m9/management/Cargo.toml`.
The `writ-manage-local knowledge MANAGEMENT_DB CREDENTIAL_FILE` and
`writ-manage-local memory MANAGEMENT_DB CREDENTIAL_FILE` commands accept
one JSON request on standard input and return the shared `/manage/v1`
response. The launcher selects all paths and the credential. Keep the
identity catalog, credentials, selected stores, and their directories
under their respective trusted owners. The binary has no fixture identity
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
windows, eligible candidate count, ordered scores and abstention reason.
The server limits queries to 256 bytes, 128 source windows, 500,000
postings, 50 matches and 64 KiB of aggregate matched text.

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

## Authorized Control Center read views

Append `--html` to a local `writ-manage-local memory` or `knowledge`
invocation to render its authorized response in the selected hybrid's shared
page template. The same `/manage/v1` request on standard input and the same
scoped Viewer credential apply. Accepted views are `memory.list`,
`memory.inspect`, `memory.graph`, `knowledge.search` and `knowledge.inspect`.
The graph links each returned relationship to its visible target within the
page. Native disclosures show source, revisions, consent, confidence and
retention. A missing score displays as “Unreported”. Retrieval inspection
displays the catalog and policy bindings, eligible candidates, allowed source
windows and abstention when provided. All source content is escaped.

The CLI writes HTML to standard output after a successful read. Refusals
return the existing error document and an unsuccessful exit status. An HTML
request for a mutation is rejected before dispatch. The comparison listener
continues to serve its configured workflows. Mounting the authorized views in
the human-facing service requires its admitted human management session
issuer, protected cookies, CSRF and Origin/Host enforcement from the
[management API contract](../../docs/control-center/management-api.md).
