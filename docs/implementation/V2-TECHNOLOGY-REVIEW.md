# Writ V2 technology review

Baseline source was `1e0501a6e092070d8a5a7400e7ae712da064b4a2`.
All six jobs passed for that exact source. The reviewed dependency lock
checkpoint `bac12a55da5182486781538130c1cc25c45c9366` is in its ancestry.
The alternatives below remain open where the required evidence is missing.
[Hosted run](https://github.com/infinri/Writ/actions/runs/47248314473)

## M5b production model and tokenizer

The implemented wire candidate is OpenAI Chat Completions. It serializes one
choice, a bounded output ceiling, optional closed tool definitions and a
terminal usage request. Translation requires the exact configured model
identifier, a valid finish reason, terminal usage, the done marker and clean
transport EOF. Settlement uses an independently authenticated reading bound to
the exact attempt. This identifies the implemented API candidate. The reviewed
inventory leaves the production model and tokenizer open.

Require an immutable provider model revision or an enforceable revision
contract, the exact vocabulary and tokenizer artifact digest, and authoritative
message accounting for roles, tool schemas, arguments, system framing and any
provider-added framing. Compare a provider-maintained counter or reference
endpoint with a locally packaged exact tokenizer plus the provider's documented
framing. A local encoding table alone cannot establish provider framing. A
remote count would also add egress, a dependency on provider availability,
latency and potential charges before generation. Provider usage after generation
can verify matched fixtures but cannot enforce the pre-dispatch ceiling.

Keep production selection open pending approved model and revision identifiers,
reference-count availability, framing vectors, provider terms and residency,
and a signed or checksummed artifact inventory for the tokenizer and
dependencies. Measure cold load, per-request latency and peak RSS for plain and
tool messages, including empty values, Unicode and bounds. Review update
ownership and behavior on an unknown model revision. Preserve durable
reservation, independent settlement and J-2/J-8.
[Reviewed model and tokenizer evidence](../../m5/model-contracts/PRODUCTION-DECISIONS.md) ·
[Wire and counter contracts](../../m5/model-contracts/README.md) ·
[Integration inventory](M5B-COMPLETION-INVENTORY.md)

## M5b curl deployment

Require an exact executable digest, compatible architecture and ABI, TLS name
verification at the configured destination, bounded execution, a reproducible
runtime dependency closure, and a reviewed trust store with a documented
rotation owner. Compare a target-distribution security-maintained package with a
separately built minimal curl artifact and reviewed runtime inputs. Distribution
packages reduce in-house rebuilding and pull in the distribution's shared-library
closure. A dedicated artifact can narrow enabled features and make installation
inputs explicit, but puts patching, license inventory and reproducible builds on
the release team. Measure staged bytes, fresh invocation time, peak RSS and
loopback TLS behavior for the exact candidate. A binary digest alone does not
identify its loaded libraries or trust anchors.

Keep deployment selection open until the designated OS/architecture, exact
package provenance, runtime library identities, trust source and rotation
policy are reviewed together. Verify the resulting package and failure modes
on the designated host. The installed DHI Debian 13 build, `8.14.1-2+deb13u7+dhi1`,
measured 9.375 ms p50 and 10.814 ms p95 for 30 fresh warm-cache
`curl --version` processes, with 12,760 KiB maximum RSS. These samples
measure process startup. The candidate review records the upstream Debian
alternative, repository hashes, native dependencies and current CA contents.
[Exact curl candidates and trust evidence](../../m5/model-contracts/PRODUCTION-DECISIONS.md#curl-deployment-profile) ·
[Staging contract](../../m5/model-contracts/README.md)

## M7 retrieval

Compare the incumbent V1 ONNX/HNSW/Tantivy pipeline with V2's weighted lexical
candidate and the V1 Tantivy 0.27.0 keyword arm. Preserve exact scope
authorization outside retrieval, provenance and abstention, deterministic
ranking within the established contract, frozen corpora and judgment inputs.
The lexical arm uses repository-native Rust and avoids new retrieval runtime
dependencies. Retaining the V1 pipeline keeps its ranking and ingestion
features and carries its search, vector and model runtime dependencies.
A keyword-only comparison does not price that whole deployment.

On the frozen comparison, V2 ordered-pair golden hit@5 was 20/47 ambiguous,
10/14 symptom and 10/12 document, against 23/47, 11/14 and 11/12 for the
V1 keyword arm. Negative abstention was 11/20 versus 0/20. Original held-out
ambiguity was 1/3 versus 3/3. Compaction preserved ordered results across
288 queries and reduced golden peak RSS from 42,952 to 29,992 KiB. Golden
median p95 was 40.38 µs and setup 413.39 ms for that compact comparison.
These sandbox runs include concurrent development load.

Keep the lexical arm as a benchmark candidate. Selection requires the
applicable full V1 pipeline, production catalog scale, independently judged
representative held-out inputs and acceptable ambiguity, symptom and document
ranking under the same budgets.
An opt-in title match improved golden document MRR@5 from 0.694 to 0.833
without improving golden document hit@5. Original held-out document hit@5
fell from 2/2 to 1/2. Retain this arm for comparison only.

The local historical V1 dependency freeze records Neo4j Python driver 5.28.8,
HNSWLib 0.8.0, NumPy 2.4.6, ONNX Runtime 1.31.1, Tokenizers 0.23.3,
Tantivy 0.27.0 and markdown-it-py 4.2.0. V1 source `ebdafe54` expects the
384-dimensional all-MiniLM-L6-v2 ONNX model and its tokenizer JSON. Its
export script uses a model name without a revision pin. Obtain the original
authenticated artifacts or review an explicitly revision-pinned reconstruction
with documented differences. Reproduce scoped document ingestion and its
context budget as well as vector, graph and routing stages.
[Raw comparison methodology and results](../../m7/retrieval-harness/README.md)

## M8 graph

The approved stack places Neo4j behind GraphPort. Compare Neo4j adapter
profiles and use the in-process durable fixture as a baseline for the state
and projection contracts. Require exact scope and revision binding,
bounded traversal, provenance, revocation and retention checks before result
release, verified restore and erasure qualification. A projection needs an
independent authoritative visibility check even when its watermark is current.
The local fixture avoids service and driver operations. An external projection
adds deployment, indexing, backup, patching and reconciliation obligations,
which must be measured against its traversal and scale benefits.

Keep graph deployment selection open. Review the target Neo4j edition, driver,
schema and consistency semantics, security configuration
and maintenance ownership. Measure import and rebuild time, lookup latency,
resident memory and disk at the same fixture scale and under realistic churn.
The synthetic authority and SQLite fixture do not supply external graph
performance or erasure qualification. At 1,024 synthetic nodes, median
traversal p95 was 26.22 ms for in-memory and 118.95 ms for SQLite, with
median setup of 2.86 and 123.11 ms and peak RSS of 29,016 and 37,712 KiB.
Both returned the same ordered digests. The SQLite file occupied 827,392 B.
[Recall contract](../../m8/STORAGE-CONTRACT.md) ·
[Recall fixtures](../../m8/README.md)

## M9 Control Center

Compare server rendering, client rendering and hybrid delivery over the same
authenticated management boundary. Require offline operation, CLI status
parity, no private data in UI payloads, accessible state and focus, and
deterministic installation, update and rollback. The prototypes use the same
Python standard-library host and local browser assets. Client rendering owns
more rendering and error logic in JavaScript. Hybrid adds partial updates and
focus transitions. Server rendering has a complete document at navigation.

The five-sample Chromium fixture recorded median next-page times of
65.13, 60.42 and 32.24 ms for server, client and hybrid. Fixture host RSS was
25.68, 25.68 and 25.77 MiB. Browser RSS, package sizes, rollback trials and
measurement limits are in the ADR. Keep the decision open through supported
screen-reader trials, automated accessibility and zoom checks, production
package measurement, authenticated operations and moderated usability.
[Control Center comparison and raw evidence](../../m9/UI-TECHNOLOGY-ADR.md)

A fresh one-sample Chromium 156.0.8078.79 run after coordinated snapshot
capture was added passed all three modes' keyboard bypass, accessible status,
200% browser zoom, update and rollback checks. The server, client and hybrid
fixture archives were 13,959, 14,412 and 14,456 bytes. Single audit continuation
observations were 68.41, 65.99 and 35.10 ms respectively. Fixture archive sizes
exclude production services and the browser distribution.

## M10 PostgreSQL and driver

PostgreSQL is the enterprise storage target. SQLite serves the separately
approved offline profile. Select an exact supported PostgreSQL patch, client
driver and deployment profile as one reviewed combination. Evaluate a native
Rust PostgreSQL driver and a libpq-backed driver against the existing Rust
storage boundary. Native Rust carries its own protocol and TLS dependencies.
Libpq adds native ABI, runtime package and distribution patching commitments.
Neither candidate has a reviewed version lock or adapter benchmark here.

Require a transaction proof for atomic approval consume and reservation, scoped
quota and ownership fencing across processes, pool-safe identity, exact receipt
recovery after commit uncertainty, migration and rollback, and restored audit
integrity. Approve source and runtime package provenance and test tenant
isolation under the selected deployment configuration. Keep version and driver
selection open through the actual disposable PostgreSQL workloads, with setup
and migration cost, lock waits, throughput, outcome-specific latency, client
and server memory, disk and dependency review. The synthetic quota baseline
does not measure PostgreSQL.
[Storage contract](../../m10/storage-fixtures/POSTGRESQL-CONTRACT.md) ·
[Benchmark protocol](../../m10/storage-fixtures/POSTGRESQL-BENCHMARK.md) ·
[Exact Debian and DHI candidates](../../m10/storage-fixtures/POSTGRESQL-CANDIDATES.md)

## M6 disposable implementation assessment

Review of the closure checklist, registry, evaluator, publication and
management paths found no further discrete implementation gap within the
approved disposable scope. Governed publication needs a deployment-owned
publisher trust source, exact signed pair selection, authenticated ingress
and use-time trust checks. Governed enforcement and audit need verified M5
host foundations, complete deployed enforcement bindings and attributable,
causally ordered audit evidence. D-061 quorum and scoped waiver composition
need reviewed independent assignments, deployed policy and trust, exact
attempt evidence and the separate human ceremony. Independent legacy rule
review still stands at 0 of 288. Reviewed enforcement bindings and
separate authorization are required before legacy import.
[M6 closure and integration checklist](M6-CLOSURE-CHECKLIST.md)
