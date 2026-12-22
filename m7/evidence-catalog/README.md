# M7 evidence catalog and retrieval fixture

The `writ-evidence-catalog-fixture/1` Rust interface computes a digest over the original bytes with the kernel's SHA-256 implementation. Evidence addressing and provenance remain scoped to the exact tenant and project using the shared Writ identifier grammar. A lookup of several canonical `sha256:<hex>` digests returns a complete verified set or an error. Recording the same payload preserves distinct source observations without duplicating the payload.

Advisory retrieval requires a primary result covering at least one quarter of the weighted query. Distinct case-insensitive content terms carry scope-local rarity weights, including absent query terms in the total. The primary must fit both the count and original-payload byte budgets. If no evidence qualifies, the inspector distinguishes insufficient evidence from no matching terms or no fitting payload.

BM25 selects a qualifying primary and further results from the exact selected scope (`k1=1.2`, `b=0.75`). Further results may satisfy the primary test or match at least two distinct terms covering a quarter of the indexed query weight. The integer `score_micros` reports this first-stage BM25 score in millionths. Ties prefer publisher-assigned authority, admitted observation time, then digest.

The reader checks at most five leading results that already fit together. It adds matched coverage weight and four points per additional consecutive query word in the longest matching phrase within the first 8 KiB of each payload. Phrase matching includes stop words. Another qualifying primary must beat the initial primary’s combined score by at least 20% for this stage to reorder the shortlist. The chosen primary leads, then remaining shortlisted hits follow combined score with the first-stage order breaking ties. The caller’s count limit selects a prefix. Retrieval supplies advisory context only.

Each exact scope can activate a digest manifest using the expected active revision. Refresh validates every scoped digest before activation. Rollback revalidates prior membership and activates it under a new revision, so stale updates cannot succeed after rollback. Retiring an inactive manifest removes its rollback target while keeping the cataloged bytes and source observations. Active reads return the revision even when the ranked result is empty. Manifests pin payload membership. Source observations remain additive.

On Unix, `DurableCatalog` persists these same records and generation
transitions in an existing private directory. `create` initializes the
checkpoint once. After `open`, use `snapshot` for a verified read and pass
its checkpoint revision to any mutation. Generation mutations additionally
require the expected active revision for the exact scope. Independent
writer handles serialize through an advisory file lock. Readers pin one
checkpoint across atomic file replacement. The checksum covers the
checkpoint revision, evidence bytes, observations and all retained
generations. Opening verifies each content digest and validates all
retained generation references.

The batch ingestion operation records multiple payload and observation pairs
for a single scope in one checkpoint, or leaves that checkpoint intact
when a record fails validation. Returned digests follow input order. Identical
payloads still share one scoped record with separate source observations.
The accepted batch fits the checkpoint byte limit when counted as separate
records. The merged checkpoint must also fit after deduplication.

`record_and_refresh` publishes a scoped batch and activates an explicit
digest manifest in one checkpoint. Membership can combine previously
cataloged evidence and evidence from the batch. A failure in either step
discards both changes. Supply both the expected checkpoint and the expected
active generation to fence stale writers.

An explicit retention sweep expires scoped evidence when all its
observations precede the caller's cutoff and no active or retained rollback
manifest references its digest. The exact checkpoint revision fences the
sweep, which commits all removals together. A new ingestion of the same
bytes can record the digest again. The sweep removes records from the
current checkpoint. Previously pinned reads, storage remnants and backups
remain subject to deployment retention controls.

A successful write syncs the staging file and directory. If directory
sync fails after replacement, the outcome is uncertain. The error carries
the attempted checkpoint revision and content digest. Pass both values to
`confirm_commit`. It verifies the exact checkpoint and retries the directory
sync while holding the writer lock. It leaves the revision unchanged and
returns a pinned snapshot after successful sync. A repeated sync failure
retains the same uncertain identity. A different revision or mismatched
digest requires operation-specific reconciliation.
A later cooperating writer can discard a staging file left by
an interrupted writer. Keep the directory and lock file under the same
trusted owner for the life of the store. This adapter rewrites a bounded
64 MiB checkpoint and requires local filesystem support for locking,
atomic rename and directory sync.

A verified snapshot can build a reusable, project-local lexical index with
`snapshot.catalog().index_active(scope, max_postings)`. It verifies every
member of the exact active generation and indexes distinct UTF-8 term and
document pairs up to the caller's posting limit. Non-text evidence remains
available by digest. A failed build returns an error without publishing an
index. Indexing charges each new term-document pair as it reads the document
and can refuse immediately when the posting cap is reached. The index borrows the snapshot catalog, exposes the generation
revision, and uses the scan's score, digest tie-break, and query limits. It
trades build time and memory for lower cost on repeated queries.

For a local query handler, call `DurableCatalog::with_scoped_reader` with the
existing directory, the caller's `ReadPin` and `ReadLimits`. The pin binds
the checkpoint revision and digest as well as the authorized tenant, project
and active generation. The handler receives a read-only `ScopedReader` and
can issue multiple advisory queries against one index. The caller fixes
the posting cap, result count and payload-byte budget before accepting query
text. Reopening checks all pins again, while an already-open session
continues reading its original snapshot across a writer's refresh.

A verified snapshot's `catalog().observation_document` exports one recorded
source observation under the Evidence 2.0 contract. Supply the authorized
scope, content digest, recorded source and observation time, and the caller's
evidence and task IDs. The catalog rechecks the original bytes and source
membership. The document reports context with an empty claim list and
unverified status. A missing observation, wrong scope or timestamp outside
the contract's supported date range refuses export.

The checksum detects storage corruption. Caller authentication,
authoritative freshness, evaluator claim bindings, physical retention
and restore fencing still require their applicable integration. Ranker
acceptance and storage sizing remain separate evaluations.
See the [offline V1 golden-query harness](../retrieval-harness/README.md).

See [M7 and CO-M7-01](../../docs/implementation/TASKS.md).

Use the pinned Rust toolchain and an existing locked build of `writ-kernel`.

```sh
rustc --edition=2021 -D warnings --test m7/evidence-catalog/lib.rs \
  -L "dependency=$WRIT_TARGET/debug/deps" \
  --extern "writ_kernel=$WRIT_TARGET/debug/libwrit_kernel.rlib" \
  -o "$WRIT_TEST_DIR/evidence-catalog-tests"
"$WRIT_TEST_DIR/evidence-catalog-tests"
```

Install the local advisory reader with `cargo install --locked --path
m7/evidence-catalog --root "$PREFIX"` (one command). A trusted launcher
supplies the existing private catalog directory, tenant, project, checkpoint
revision and canonical SHA-256, active generation, posting limit, match limit
and payload-byte budget. Supply the query as UTF-8 on standard input. For
example, using independently retained bindings:

```sh
printf '%s' "$QUERY" | "$PREFIX/bin/writ-evidence-read" "$CATALOG" "$TENANT" "$PROJECT" \
  "$CHECKPOINT_REVISION" "$CHECKPOINT_DIGEST" "$GENERATION" "$MAX_POSTINGS" "$MAX_MATCHES" "$CONTEXT_BYTES"
```

The output is one canonical `writ-advisory-retrieval/1` document containing
ranked text and its evidence digests. An unknown term returns an empty match
list. Invalid pins, an unavailable generation or a query above 256 bytes
refuse with a nonzero exit. The reader checks a serialized pin against the
decoded checkpoint before serving. The integrating launcher owns caller
authentication and selection of the permitted scope and budgets.

Append `--lines` to the command for a pinned session. Each LF-delimited UTF-8
query gets one flushed canonical JSON response and the same per-query byte
and match limits. An unterminated final line is also a query. The process
builds the index once for the session. Close it and reopen with a fresh pin
when the launcher requires a newer generation or its authority changes.

### Inspect a scoped query

Add `--inspect` to the installed `writ-evidence-read` invocation above to see how the active lexical generation answered the query (CC-K02/07). The same checkpoint digest, scope, generation and posting, match and context limits apply. The trusted caller fixes these inputs after authorizing the read. The command performs no authentication itself.

The inspection returns the ordered result digests with matched-term counts, coverage weights, BM25 scores and both full and indexed query weights. It reports the number of candidates that meet the coverage threshold and individually fit the context budget, the applied scope and generation, and the match and byte ceilings. A null candidate count means a zero budget stopped the query before candidate evaluation. An empty result distinguishes no term match, insufficient evidence, no fitting payload and a disabled match or byte budget. `--lines` can inspect several queries from one pinned generation. Inspection omits document text. The trusted launcher can narrow the generation to exact source references and inclusive observation-time windows using one or more `--source-window SOURCE FIRST_UNIX_SECONDS LAST_UNIX_SECONDS` options. Use `--no-sources` for an empty selection. The same recorded observation must satisfy both conditions. Filtering precedes indexing, scoring and output budgeting. Filtered inspection v2 includes the applied windows and counts only eligible candidates. An unfiltered invocation keeps the v1 contract. The launcher still needs the current curator policy, authority classifications and authenticated session to select these windows for a managed read.

### Retrieval runtime egress (V2-TEL)

The local lexical reader declares no external destinations. Required Linux CI
runs its process-level retrieval, batch, inspection and refusal tests in a
fresh loopback-only network namespace. The reader runs unprivileged with an
HTTP/HTTPS allowlist proxy configured. The proxy denies all destinations.
Local IPv4 and IPv6 routes make direct traffic observable on the same
interface. CI requires zero proxy requests and zero transmitted packets
during the workload, then verifies both the proxy rejection and the two
direct packet counters with control traffic inside the namespace. A change
of retrieval runtime must exercise the replacement runtime in this gate.

### Evidence at protected promotion (CO-M7-01)

The Unix `promotion` feature supplies `PromotionCatalog` to
`Broker::with_evidence_catalog`. The broker resolves every digest named by
the authenticated record and its runner attestations in the sealed tenant
and project. A fresh protected promotion with named evidence refuses if
resolution is unavailable. Receipt replay retains its existing meaning.

Trusted composition supplies an existing catalog and a separate service-owned
admission directory for the scope. The operator retains this directory
independently across content restores. After independently authorizing a
checkpoint and active generation, `admit(previous, next)` verifies the
content store and publishes the pin using an exact compare-and-swap, file
sync, rename and directory sync. The first admission requires an empty
slot. An exact retry confirms an uncertain publication. Use the same
directory and lock identities for their entire lifetime. Restore content
only with the writers stopped and consumers drained.

Each resolution verifies the current checkpoint, active membership and
payload digests. Shared locks on the admission directory and catalog hold
that selection through the SQLite promotion transaction. A restored
checkpoint must match the independently retained pin. Provisioning those
storage authorities and activating a governed deployment retain the M5
integration gates.
