# M8 Recall fixture

Run `python3 -B -m unittest discover -s m8` from the workspace root.

The `writ-recall-graph-fixture/1` typed Python interface uses an exact tenant and project pair and a synthetic caller-supplied
observation time. Consent binds the subject, lineage and revision to the
memory text digest and a canonical `sha256:<hex>` M7 catalog evidence reference.
Tenant and project use the shared Writ identifier grammar. Visibility is
bounded by consent, observation time, revocation and retention. A new
revision supersedes its predecessor immediately. Expiry of the newer revision
never revives the previous revision. Imports are atomic and replayable for
identical records. A tombstone prevents deleted content from reappearing.

The per-scope retention sweep permanently removes expired revision text and
edges that touch those revisions. It retains consent bindings, content digests
and revision numbers to reject conflicting replays and accept valid successors.
Exact replay of expired memory rows leaves them expired. Edges with purged
endpoints are refused. Deleting a lineage also removes its consent bindings and
revocations and retains its lineage and used consent identifiers as tombstones.
The per-scope sweep time cannot move backwards.

Edges pin both endpoint revisions and their own evidence reference. The
deterministic traversal limits depth, returned nodes and inspected edges.
Contradiction is an explicit relation. The model supplies provenance and
observations for development fixtures. The typed read port passes exact scope
and traversal budgets into the backend. The caller checks returned scope,
memory lifetimes, exact edge revisions, origin reachability, depth and
result budgets. Invalid responses raise a contract error. Reported backend
outages produce an explicit unavailable status with empty results.
The [durable storage contract](STORAGE-CONTRACT.md) describes the intended
transaction and recovery boundaries for a reviewed implementation.

The synthetic traversal's truncation flag describes the candidate scan budget.
Production review must account for same-scope edges withheld by consent,
retention or revision checks before exposing a truncation signal to callers.

The projection read fixture models the independently sourced visibility check.
It compares the projection to a freshly pinned authority view after receiving
the graph result, then checks every returned memory and edge against that
view. Tests cover revocation during a read, a deletion hidden behind a current
watermark, edge provenance mismatch, and authoritative outage. The fixture
uses copied in-memory state and synthetic scope and time.

## Local graph adapter baseline

Run `python3 -B m8/benchmark_graph.py memory --nodes 256` and repeat
with `sqlite`. The 32-, 256- and 1024-node inputs each use one synthetic
scope, a directed chain, exact revision-one edges and 30 bounded traversals.
Each traversal checks projection results against a fresh authoritative read.
The benchmark checks the expected order and emits raw durations and an
ordered-result digest. Three fresh alternating processes per mode and size
recorded matching ordered-result digests for each size.

| Nodes | Setup median (memory / SQLite ms) | Query p95 median (memory / SQLite ms) | Peak RSS median (memory / SQLite KiB) | SQLite file (bytes) |
| ---: | ---: | ---: | ---: | ---: |
| 32 | 0.16 / 117.11 | 1.04 / 4.47 | 28,352 / 29,284 | 40,960 |
| 256 | 6.97 / 95.05 | 5.68 / 21.87 | 28,600 / 30,680 | 217,088 |
| 1024 | 2.86 / 123.11 | 26.22 / 118.95 | 29,016 / 37,712 | 827,392 |

The Debian sandbox used CPython 3.14.10 and SQLite 3.46.1 under concurrent
development load. Setup includes import and, for SQLite, durable store
creation. Query time includes the fresh authority view and response checks.
The in-memory path copies its graph and SQLite decodes the whole scoped state.
Those operations dominate at larger sizes even though traversal is bounded.
Evaluate reviewed Neo4j driver and deployment candidates behind GraphPort
on these traversal semantics and larger graphs with churn, recording their
own client and server costs, consistency, tenant isolation and retention.

## Neo4j GraphPort

`Neo4jGraphPort` stores the exported Recall topology as scoped Neo4j nodes
and relationships. It checks that replacements match the current scope,
store generation and revision. It commits the new graph and watermark
together. Publication and exact replay read back the retained topology in
the same scope-locked statement. The adapter normalizes that readback and
acknowledges it only when its digest agrees with the checkpoint and the
submitted snapshot. An exact replay preserves the materialized graph and
returns unavailable when its retained topology disagrees. Neo4j holds
node revision and visibility intervals and edge provenance. The authority
store retains the memory text and supplies it only after a fresh view
matches the projection binding. The service's existing authority read
rechecks the result before release.

The conventional transport uses Neo4j Community 5.26.32's authenticated
[Query API v2](https://neo4j.com/docs/query-api/current/) over loopback.
It uses Python's standard-library HTTP client and the existing Python
GraphPort contract. The adapter reads the full capped scoped topology for checkpoint
verification and performs the bounded advisory walk locally. It uses two
fresh authority reads when called through `projected_advisory_walk`.

Against a disposable authenticated Neo4j instance, run both the tests
and the comparable 1024-node chain workload. Supply the loopback HTTP
port and a file holding the disposable instance password.

```sh
WRIT_M8_NEO4J_PORT="$port" WRIT_M8_NEO4J_PASSWORD_FILE="$password_file" \
  python3 -B -m unittest discover -s m8
python3 -B m8/benchmark_graph.py neo4j --nodes 1024 --samples 100 \
  --neo4j-port "$port" --neo4j-password-file "$password_file"
```

One 100-query adapter run returned the exact expected order throughout
with result digest
`bc1af7e721d55336f1f4da1a3994b69b33bc6f64462e1ba0f8a69797c02f9c21`.
Setup took 1,984.24 ms. Median and p95 query latency were 178.66 ms and
242.98 ms. Client peak RSS was 40,564 KiB, and the SQLite authority
occupied 892,928 bytes. These measurements include scoped graph
serialization and the independent authority checks. The graph server's
process and storage footprint are measured separately. A raw four-hop
Cypher query performs different work.

The real-server test exercises schema setup, scoped graph import, exact
replay, rejection before the projection's observation time, revocation,
and stale writer refusal. A retained 32-node scope returned the exact bound
walk after a disposable server restart, and replay preserved all 32 node
identities. Lifecycle integration still requires approved
identities and transport, coordinated restore with a fresh store generation,
and physical erasure qualification.

### Bounded adjacency reads

`Neo4jBoundedGraphPort` pins the exact scope, store generation, authority
revision, observation time and projection digest for all graph queries
in one walk. It asks Neo4j for ordered, visible adjacency prefixes with
the remaining edge budget and one overflow candidate. The independent
authority checks each prefix, including the overflow candidate, before
the adapter uses it. This catches omitted in-budget edges and keeps the
truncation signal tied to authoritative visibility. The existing service
read checks the result against a fresh authority view before release.
Publication and exact replay still verify the full retained snapshot.

Run the preceding benchmark with `neo4j-bounded` for this read path. In
one paired 1,024-node replay with 100 walks per arm, both returned the
same ordered result digest recorded above.

| Measure | Full snapshot | Bounded adjacency |
| --- | ---: | ---: |
| Query p50 | 158.21 ms | 192.42 ms |
| Query p95 | 222.03 ms | 262.51 ms |
| Peak client RSS | 40,988 KiB | 39,452 KiB |

The bounded port limits graph response size. Neo4j may still scan and sort
each requested node's outgoing edges. Both paths read the complete scoped
SQLite authority. The additional loopback requests coincided with higher
latency on this chain workload, so the full-snapshot port remains the
default. Rust transport integration and performance qualification remain
open.


## Rust Neo4j adapter

The isolated `m8/neo4j` crate uses Neo4j Community 5.26.32 Query API v2 with
Hyper 1.12.0, hyper-util 0.1.21, Tokio 1.54.1 and hyper-rustls 0.27.10 with
rustls 0.23.48 and ring. This uses the verified acquisition bundle and the
same Query API and canonical projection digest as the Python reference.
The Bolt candidate would require a separate Chrono-sensitive dependency
closure. This adapter has its own lock while the workspace dependency
fingerprint and shipping integration are reviewed.

The client targets one fixed database endpoint, uses an operator-provisioned
root store for TLS, reuses HTTP/1.1 connections, rejects redirects, and
bounds request and response bodies to 16 MiB. The cleartext constructor
requires a literal loopback address for disposable tests. Run the idempotent
schema setup with the migration account before using a runtime account.
The setup checks the exact composite scope constraint and memory lookup
index definitions. Publication binds edges to the ordered node references
created under the publishing scope in the same transaction. It does not
have to seek by memory ID across other scopes with the same IDs.

Publication checks the exact prior checkpoint and replaces one scope in a
single Neo4j transaction. Non-detaching deletion prevents another scope's
membership or incident relationships from being removed when the store is
inconsistent. The client checks the returned topology against its digest
and input. The Query API can commit before client verification completes.
Resolve a lost or invalid response by replaying the exact input or checking
an independently retained checkpoint. Backup inspection of a staged
instance checks its latest topology against that checkpoint.
For coordinated candidate inspection, the SQLite authority can check its
state and ordered operation receipts and export the complete payload-free
projection in the same read transaction. The Python graph port checks that
export and the staged graph against the coordinator's expected projection
digest. Rust `verify_restore_with_authority` accepts the equivalent verified
authority export and checks the complete scoped checkpoint in both stores.
These operations are read-only. The coordinator retains the current
checkpoints and supplies its fence and new generation at activation.

A successful advisory read follows scope admission, the bounded Neo4j
read, a fresh transaction-pinned authority view, and final confirmation
of the same admission. The authority verifies content, consent and exact
revision-bound edge provenance. Neo4j contains topology, visibility and
provenance references. The traversal checks one authorized overflow
candidate before marking truncation. Revocation, deletion or generation
changes at the authority can therefore withhold a stale graph immediately.
The adapter reads and checks the complete capped topology before walking.
It decodes compact positional records, rejects unexpected topology
properties, requires each stored relationship's endpoint IDs to agree with
the actual source and target, and recomputes the exact checkpoint digest. It then seeks each
visited origin's sorted outgoing edge range and the visible target nodes
directly. The bounded network adjacency experiment remains in the Python
reference. Workload qualification with a durable authority remains open.

Run with pinned Rust 1.99.1 and the verified offline registry source.

```sh
manifest=m8/neo4j/Cargo.toml
cargo fmt --manifest-path "$manifest" -- --check
cargo clippy --offline --locked --manifest-path "$manifest" --all-targets -- -D warnings
cargo test --offline --locked --manifest-path "$manifest"

export WRIT_M8_NEO4J_PORT="$port" WRIT_M8_NEO4J_PASSWORD_FILE="$password_file"
cargo test --offline --locked --manifest-path "$manifest" --lib \
  graph::tests::foreign_relationship_rolls_back_scoped_replacement -- --exact --ignored
cargo test --offline --locked --manifest-path "$manifest" --test disposable -- \
  --ignored --skip measure_chain --skip measure_concurrent_chain \
  --skip server_restart_phase --skip tls_requires_correct_server_name
WRIT_M8_MEASURE_NODES=1024 WRIT_M8_MEASURE_SAMPLES=100 \
  cargo test --release --offline --locked --manifest-path "$manifest" \
  --test disposable measure_chain -- --exact --ignored --nocapture
WRIT_M8_MEASURE_NODES=4096 WRIT_M8_MEASURE_SAMPLES=10 WRIT_M8_MEASURE_WORKERS=4 \
  cargo test --release --offline --locked --manifest-path "$manifest" \
  --test disposable measure_concurrent_chain -- --exact --ignored --nocapture
```

For the restart test, give all phases the same fresh
`WRIT_M8_RESTART_SCOPE` and private `WRIT_M8_RESTART_CHECKPOINT` file path.
Run `--test disposable server_restart_phase -- --exact --ignored` with
`WRIT_M8_RESTART_PHASE=publish`, stop Neo4j, repeat with `stopped`, then
restart Neo4j and repeat with `reopened`. For the HTTPS test, enable the
disposable server's loopback HTTPS connector with a certificate whose DNS
SAN is `localhost` and whose issuer is a disposable CA. Supply
`WRIT_M8_NEO4J_HTTPS_PORT` and the CA's DER file as `WRIT_M8_NEO4J_ROOT_DER`.
Run `--test disposable tls_requires_correct_server_name -- --exact --ignored`
to check publication and readback plus certificate name rejection using the
same endpoint via its IP.

The optional Rust SQLite authority reads the existing local Recall store.
The service still has to supply authenticated admission and trusted time
and bind the runtime to the correct authority file and store generation.
The original chain measurements below used an in-process synthetic Rust
authority. Governed
database identities and credentials, restore activation with a new
generation, and independent erasure and restored-state qualification
remain subject to their protected requirements.

### Disposable Neo4j measurements

The real Neo4j 5.26.32 server used the verified Debian OpenJDK
21.0.13+9-1 build. The benchmark measured one directed chain, ten warmup
queries, a four-hop walk per sample, exact result checks and one fresh
synthetic Rust authority view per query. The Rust harness used the
1.99.1 test profile. Each rebuild published a succeeding scoped revision
and verified retained topology. The fixture scopes were added to the
retained disposable database during the session.

| Working tree | Nodes | Samples | Import ms | Exact replay ms | Rebuild ms | Query p50 ms | Query p95 ms | Serial queries/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial unindexed Rust path | 1,024 | 100 | 3,594.978 | 1,692.125 | 3,101.283 | 54.301 | 75.808 | 17.391 |
| Indexed typed path with scoped deletion guard | 1,024 | 100 | 4,136.783 | 2,451.484 | 3,062.538 | 46.436 | 67.975 | 19.950 |
| Indexed typed path before scoped deletion guard | 4,096 | 30 | 26,820.369 | 14,632.365 | 19,869.771 | 145.843 | 169.916 | 6.792 |
| Indexed endpoint membership lookup | 1,024 | 100 | 170.276 | 90.627 | 223.177 | 41.543 | 66.888 | 22.157 |
| Indexed endpoint membership lookup | 4,096 | 30 | 812.086 | 359.722 | 1,490.397 | 141.937 | 173.155 | 6.889 |
| Indexed endpoint membership lookup, 512 MiB heap | 10,000 | 20 | 12,810.518 | 1,180.679 | 5,460.369 | 343.586 | 382.390 | 2.848 |

The initial 4,096-node unindexed attempt exceeded the 30-second import
deadline. A subsequent 4,096-node run with the scoped deletion guard
completed import, replay and the lookup samples, then exceeded the
30-second rebuild deadline. Looking up each candidate's incoming scope
membership brought the guarded 4,096-node rebuild under that deadline.
At 10,000 nodes the final path completed import, replay and 20 lookup
samples, but the server returned `Neo.TransientError.General.OutOfMemoryError`
on rebuild with a 256 MiB maximum heap. The 512 MiB run completed all
phases, peaked at 29,288 KiB client RSS and 914,672 KiB sampled server RSS,
and left 29,031,766 apparent bytes (26,591,232 allocated) in the shared
database files. The complete topology digest and authority checks still apply. These are single local runs under shared
sandbox load and have different server warmup histories.

The guarded 1,024-node run peaked at 17,264 KiB client RSS and 580,136 KiB
sampled server RSS. At that point the shared database files totaled
11,264,029 bytes and the transaction logs totaled 538,968,064 bytes,
including preallocated logs and previously retained fixture scopes. The
first indexed 4,096-node run peaked at 17,196 KiB client RSS and 647,160
KiB sampled server RSS. With endpoint membership lookup, the 1,024-node
run peaked at 17,116 KiB client RSS and 664,040 KiB sampled server RSS, and
the 4,096-node run peaked at 17,200 KiB client RSS and 671,952 KiB sampled
server RSS. After the 4,096-node run the shared database files totaled
12,224,169 bytes, with 538,968,064 bytes in the transaction logs.

The authenticated restart check took 8,838 ms
from issuing the Neo4j start command to completing checkpoint verification
and a bounded read. The outage phase withheld the projection, and the
restarted instance returned the retained five nodes and four edges. The
HTTPS check completed publication and readback using the disposable CA,
and the same certificate was rejected when addressed by its unlisted IP.

### Scoped endpoint and compact topology measurements

A separate authenticated Neo4j 5.26.32 instance used the same OpenJDK and
pinned Rust builds, a 512 MiB maximum heap, and a 64 MiB page cache.
Transaction log preallocation was disabled for this disposable instance.
The earlier adapter and the optimized source each ran 20 samples per size
after ten warmups. Both runs verified the complete topology and used the
synthetic authority view. Rebuild replaced the whole scoped projection at
a succeeding revision. The two passes ran sequentially with different
warmup histories and background sandbox load.

| Adapter | Nodes | Import ms | Exact replay ms | Rebuild ms | Query p95 ms | Serial queries/s | Client peak KiB | Sampled server peak KiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Indexed endpoint baseline | 1,024 | 6,287.9 | 433.8 | 2,558.0 | 156.0 | 9.58 | 15,696 | 486,112 |
| Scoped node references | 1,024 | 1,090.7 | 180.6 | 809.7 | 58.5 | 20.74 | 15,732 | 579,920 |
| Indexed endpoint baseline | 4,096 | 3,151.4 | 1,032.0 | 3,578.9 | 356.9 | 3.53 | 16,204 | 733,296 |
| Scoped node references | 4,096 | 860.6 | 401.7 | 1,494.8 | 184.5 | 6.49 | 16,404 | 666,392 |
| Indexed endpoint baseline | 10,000 | 5,642.9 | 1,146.6 | 9,094.3 | 1,160.5 | 1.23 | 29,444 | 923,984 |
| Scoped node references | 10,000 | 2,247.7 | 1,134.3 | 2,553.2 | 431.8 | 2.74 | 29,844 | 898,244 |

The earlier retained 10,000-node result above had a 5,460.4 ms rebuild and
382.4 ms query p95. The new path completed the rebuild in 2,553.2 ms in this
run. The measurements do not establish a query latency or RSS improvement
relative to that retained result. The bounded walk avoids a whole-snapshot
adjacency map and checkpoint hashing streams canonical JSON into SHA-256
without allocating another complete serialized snapshot. The full topology
still crosses the wire on each query. A 256 MiB heap accepted import,
exact replay and reads at 10,000 nodes, but the adapter reported the rebuild
as unavailable. A separate readback after commit also failed in an
experiment. The adapter retains the same-statement readback.

Four simultaneous clients sharing the transport completed 40 verified
lookups on a 4,096-node graph at 8.26 lookups/s, with 660.2 ms p95.
Compared with the serial measurement above, throughput increased and
per-request latency also increased. The loopback restart, outage,
checkpoint readback, tenant isolation, revocation, competing revision
fence, foreign relationship rollback, retained property validation and
HTTPS server-name checks passed with the optimized adapter.

### Coordinated restore and release-profile measurements

The Rust and Python adapters verified both relationship endpoint properties
against the stored graph endpoints. The live SQLite/Neo4j candidate check
rejected a mismatched receipt digest, a different observation time and
inconsistent or absent endpoint properties. A Rust candidate check also
rejected an authority export missing an edge.

The December 7 release-profile run used pinned Rust 1.99.1, a warm Neo4j
5.26.32 instance with 512 MiB maximum heap and 64 MiB page cache, and
synthetic scoped chains. Each serial run used ten warmups and twenty
measured four-hop reads, including full checkpoint and authority checks.
The client capped the request buffer during JSON serialization.

| Nodes | Import ms | Exact replay ms | Rebuild ms | Query p95 ms | Serial queries/s | Client peak KiB | Sampled server peak KiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,024 | 89.783 | 39.176 | 119.704 | 16.126 | 76.026 | 15,792 | 778,972 |
| 4,096 | 361.715 | 152.248 | 587.402 | 66.085 | 22.564 | 15,728 | 782,800 |
| 10,000 | 673.936 | 423.311 | 1,156.189 | 136.502 | 9.017 | 25,084 | 948,892 |

Four independent Rust threads, each with its own warmed runtime and
connection, completed forty verified reads of the 4,096-node projection at
41.368 queries/s and 129.830 ms p95. Earlier interleaved release-profile
controls on the same server before adding the request-buffer cap returned
35.88–38.11 queries/s with a shared runtime and 35.01–37.63 queries/s with
independent runtimes. Both groups used the same synthetic authority.
The earlier serial pass had query p95 of 39.524, 266.449 and 265.958 ms
at the same three sizes. Server warmup and concurrent sandbox engineering
varied across runs, so these measurements cannot attribute the differences
to a code change or establish enterprise capacity.

The release-profile restart exercise published a fresh scope and checkpoint,
withheld reads while the server was stopped, and reopened the retained
checkpoint and verified walk after restarting the same disposable database.

### Rust durable Recall authority

The isolated adapter's `sqlite-authority` feature opens the version-one
SQLiteRecall database read-only for a caller-pinned scope and store
generation. The caller supplies a byte limit for the persisted state. A
single transaction supplies the revision and exact serialized state. The
reader verifies the scope-bound state digest, each retained UTF-8 payload
digest, consent, contiguous revision lineage, revocations, retention
watermark, tombstones, cleanup receipt bindings and exact edge evidence.
Each GraphPort read opens a fresh authority view. Previously returned
views keep their own transaction's observation.

`projection_snapshot` exports payload-free heads and provenance at the
view's observation time, with separate node and edge limits. The export
can include a future consent interval. Memory reads require visibility at
the admitted time. `restore_checkpoint` binds the state and the ordered
mutation receipt digest within one transaction. `restore_projection_snapshot`
requires both independently supplied commitments, including changes to
operation receipts at an otherwise unchanged revision. The coordinator
can pass this export to the Neo4j candidate check.

The feature uses the reviewed workspace rusqlite 0.41.1 pin with default
features disabled and the D-023 SQLite 3.54.1 static library. Its seven
additional lock entries match the workspace checksums. The December 7 OSV
query checked all 77 isolated registry packages and returned zero findings.
Default Neo4j builds retain their existing direct dependencies. Shipping
review still applies to any build selecting the SQLite authority.

With the pinned SQLite include/library environment set as for the main
workspace, run the cross-language lifecycle and recovery regressions with
`cargo test --manifest-path m8/neo4j/Cargo.toml --locked --all-features`.
The Python authority writes the durable state. The Rust reader verifies
reopen, supersession, scheduled revocation, deletion, retention, scoped
digests, journal-only commits and rejection of malformed cleanup, content
and edge records with valid outer digests. The live
`neo4j_read_uses_a_fresh_sqlite_authority_after_restart` case uses both
databases for publication, readback and paired restore inspection.

These read paths process one bounded local scope image, so SQLite work
grows with the size of that scope. Enterprise indexed authority reads,
governed writer and session integration, protected restore activation and
independent restore and erasure qualification remain open.

A separate unoptimized Rust test-profile workload exercised the actual
SQLite authority on every Neo4j read. Each worker warmed three reads and
measured ten verified four-hop reads, using its own runtime and connection.
The SQLite files were produced by the existing authority writer.

| Nodes | Workers | Reads | SQLite bytes | Reads/s | Query p95 ms |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,024 | 1 | 10 | 872,448 | 8.996 | 122.828 |
| 1,024 | 4 | 40 | 872,448 | 17.289 | 311.279 |
| 4,096 | 1 | 10 | 3,457,024 | 2.985 | 364.213 |
| 4,096 | 4 | 40 | 3,457,024 | 5.239 | 928.896 |

The full scoped state and content verification is included in these times.
The earlier optimized chain measurements used an in-process authority;
they do not isolate the SQLite cost. Reproduce this workload with the
existing disposable Neo4j port and password-file settings, node count,
sample count and worker count, using the feature-enabled test
`measure_durable_authority_chain` in the `sqlite_authority` test target.

### Reuse of validated authority metadata

Each Rust SQLite reader keeps one payload-free index for its scope. Before
consulting the index, every read opens a fresh SQLite transaction, checks
the row identity and byte limit, and hashes the complete state with its
scope, store generation and revision. A changed image undergoes complete
structural, content and provenance verification. The optional
`serde_json/raw_value` feature identifies the exact byte range of each
JSON string in that verified image. Each returned view copies just the
encoded payloads visible at its own observation time from the current
read. The reader retains identifiers, intervals, provenance and byte
ranges between requests. It releases the cache lock before copying content.
Restore still verifies the ordered mutation receipt journal in the same
transaction, including receipt-only changes.

The following alternating unoptimized Rust runs used 4,096 nodes, actual
SQLite and Neo4j, three warmups per worker and ten measured reads per
worker. Baseline and candidate had the same pinned dependencies and
verification boundary. The earlier binary performed a full decode on
every read. Shared sandbox load and server warmup varied between runs.

| Pass | One worker reads/s | One worker p95 ms | Four workers reads/s | Four workers p95 ms |
| --- | ---: | ---: | ---: | ---: |
| Full decode 1 | 2.693 | 444.163 | 5.270 | 873.162 |
| Indexed 1 | 4.057 | 267.227 | 7.243 | 651.520 |
| Full decode 2 | 2.728 | 393.991 | 5.234 | 886.833 |
| Indexed 2 | 4.055 | 299.348 | 7.641 | 636.918 |

A separate 1,024-node four-worker run alternated the same binaries using
five measured reads per worker. Rust process peak RSS was 36,924 and
37,252 KiB for full decode, and 25,288 and 25,708 KiB for indexed reads.
Process high-water marks and Neo4j RSS were sampled every 25 ms. The
server's sampled RSS grew from 729,440 to 732,816 KiB over the four runs.
The first read of a changed image still pays full verification cost and
concurrent cold readers of the same handle wait for index construction.
Hashing remains linear in scoped state bytes. Each live view keeps the
eligible text and observation from its pinned read; live views of different
revisions can therefore retain different metadata indexes until dropped.

### Bounded verification for warm SQLite authority reads

On a warm UTF-8 scope larger than 64 KiB, the Rust graph reader opens
a read-only incremental handle on the current authority row. It recomputes
the complete scope, generation, revision and state commitment in 64 KiB
chunks before reading any requested payload from that same SQLite
transaction. The read borrows the verified metadata index for visibility,
consent and provenance. Restore checkpoint checks, revision delivery and
operation receipt discovery use the same path. Cold images still receive
full structural and content validation. UTF-16 stores use SQLite's text
conversion to reproduce the version-one UTF-8 digest.

The optional `sqlite-authority` build now enables `blob` on the existing
rusqlite 0.41.1 pin. The feature adds no registry packages; the isolated
lock still contains 77 registry identities. A regression altered an
unvisited payload beyond the first chunk and retained its old revision
and digest. The warm reader refused both the walk and restore checkpoint.
A separate UTF-16LE store reproduced the original UTF-8 commitment.

Two alternating passes used the existing durable-authority measurement with
4,096 nodes, a 3,457,024-byte SQLite database and authenticated Neo4j 5.26.32.
Each of four workers warmed three reads and measured five four-hop reads.
The baseline used the materialized authority row from checkpoint `6b76273`.
Client RSS is the OS child-process high-water mark for the test invocation.

| Pass | Reads/s | p95 ms | Peak RSS KiB |
| --- | ---: | ---: | ---: |
| Materialized 1 | 7.261 | 671.168 | 54,880 |
| Incremental 1 | 7.683 | 583.928 | 49,268 |
| Materialized 2 | 6.616 | 699.544 | 54,864 |
| Incremental 2 | 8.932 | 539.326 | 49,140 |

These development-profile runs include full Neo4j topology checks and
shared-server variability. Each read still hashes all version-one state
bytes. Sublinear verification would require a different versioned authority
commitment and a compatibility path for existing stores.

### Inspect a current memory

For CC-M01 and CC-M02, a local operator with read access to the selected SQLite authority can list current memories and inspect their source, confidence, evidence digest, consent and retention deadline.

```sh
python3 -B m8/inspect_memory.py /path/to/recall.sqlite TENANT PROJECT STORE_GENERATION MAX_STATE_BYTES MEMORY_ID
python3 -B m8/inspect_memory.py /path/to/recall.sqlite TENANT PROJECT STORE_GENERATION MAX_STATE_BYTES --list 25
```

The command uses the local clock in Unix seconds and reads a single verified snapshot within the supplied byte budget. A missing, expired, revoked or otherwise invisible head returns the same empty result. Visible results carry the authority revision, observation time and advisory classification. An optional integer `confidence_basis_points` on imported consent records binds a source's reported confidence (0–10,000) to that revision and its named evidence. An omitted value remains JSON null on inspection. Records without a score preserve their original serialized form and operation fingerprint. The command omits the memory text. A list returns up to 200 current heads in identifier order. Continue using `--after NEXT_AFTER --expected-revision REVISION` from the prior response. If the revision changes, restart the query. Each page checks the current time for expiration.

For service integration, call `SQLiteRecall.inspect_memory` or `SQLiteRecall.list_memories` after authorizing the reader. The service fixes the database, scope, generation, byte budget and trusted effective time. Only the memory identifier comes from the request. Governed identity, catalog freshness and trusted clock binding remain integration gates.

### Authenticated management metadata

The management service accepts `memory.inspect` and `memory.list` in its
`/manage/v1` request envelope. Configure the host-owned identity catalog with
`WRIT_MANAGEMENT_IDENTITY_DB`. Configure the absolute interpreter,
installed M8 module directory and authority database with `WRIT_RECALL_PYTHON`,
`WRIT_RECALL_MODULES` and `WRIT_RECALL_DB`. The service selects
`WRIT_RECALL_TENANT`, `WRIT_RECALL_PROJECT`, `WRIT_RECALL_GENERATION` and
`WRIT_RECALL_MAX_STATE_BYTES` from its own configuration. The executable and
module directory belong to the service installation.

```sh
writ-manage-local memory MANAGEMENT_DB CREDENTIAL_FILE <<'JSON'
{"version":"/manage/v1","scope":{"tenant":"team","project":"project"},"operation":"memory.list","limit":25}
JSON
```

Inspect an individual revision's current head using `memory.inspect` and
`memory_id`. Continue a list using both `after` and `expected_revision`.
A scoped human Viewer grant is required. The service pins the grant through
the read and checks expiration before returning. The isolated interpreter
closes inherited descriptors before loading the reader, receives no credential
and reads within a two-second deadline. An unavailable authority produces a
refusal. The current installed catalog and local clock retain their existing
qualification boundary. The separately scoped Memory steward can preview and commit `memory.archive`
and `memory.restore`. These operations take `memory_id` and `preview: true`
for preview. Commit with `preview: false`, the returned `expected_revision`,
`head_revision` and `evidence_sha256`, a unique `idempotency_key`, and a
confirmation such as `archive memory-a`. The native store commits the actor,
operation, visibility transition and receipt together. Archived content and
incident relationships disappear from advisory reads. Restore checks current
consent, retention and evidence. A stale preview and conflicting replay refuse.

New catalogs include the `memory_stewards` scoped grant table. The catalog
owner can install the same additive schema in an existing catalog using
`m6/management/src/memory_stewards.sql` inside a transaction. Existing Viewer
grants continue to work without the extension. Grant changes append records
to the existing catalog audit. Membership does not grant policy reads.

The first visibility transition changes the inner Recall image to use
`managed_records` with ordered visibility history. Legacy readers require
`memories` and refuse such an image. Updated Python and Rust writers preserve
the image and its receipt commitments. The removal and correction operations
below use the same management boundary.

For removal, the steward previews and commits `memory.delete` to exclude a
memory from retrieval and all projected relationships immediately. The
committed operation starts the seven-day grace window. `memory.undo_delete`
restores its prior visibility while consent, retention and the grace window
allow it. `memory.finalize_delete` removes the lineage's payloads, consent
bindings and incident edges after the grace deadline, leaving the original
receipt history, removal audit and reimport tombstones. Their confirmations
are `delete ID`, `undo delete ID` and `permanently delete ID`, respectively.
The same role, scope, head, evidence, revision and idempotency controls used
for archive apply to each phase. The existing retention worker selects each
revision when the earliest of its retention deadline, consent expiry and
effective withdrawal arrives, including during the grace window. It removes
the logical payload and incident edges, keeps the revision tombstone, and
preserves the original receipt. The next sweep includes overdue payloads
from stores last swept by retention-only readers, even at the same watermark. Pending removal blocks new versions and the ordinary
single-phase cleanup route. The managed removal image uses `lifecycle_records`
so readers that only understand archive cannot return a pending deletion.

Neo4j publication contains identifiers, intervals and topology. The normal
`Neo4jGraphPort::read` checks a fresh SQLite authority revision and visible
heads and edges after reading the projection. A projection published before
removal consequently cannot supply the removed content. The removal tests
exercise the authority and scoped management command. Physical reconciliation
of a deployed Neo4j generation and erasure from replicas and backup media still
require their recorded integration and observation.

For a correction, the independent consent importer first uses
`SqliteAuthorityWriter::admit_correction` with a newly authorized successor
record. Admission stores an immutable operation fingerprint. It binds the
scope, store generation, exact predecessor content and evidence, renewed
consent, successor content digest and retention deadline. Admission does not
publish the supplied text. Management has no route to issue that receipt.

For `memory.correct`, send `memory_id`, `admission_id` and `successor`, the
exact consent, text and retention object accepted by the existing Recall
importer. Use `preview: true` to inspect the proposed successor and its
evidence. Confirm using `correct ID` with the same successor, receipt and
normal revision and idempotency fields. Configure the existing M7 catalog
and independently retained promotion admission in `WRIT_RECALL_EVIDENCE_CATALOG`
and `WRIT_RECALL_EVIDENCE_ADMISSION`. The service holds the current catalog,
active generation and exact source observation through the native commit.
The owner checks the steward grant, consent, withdrawal tombstones, pending
removal, parent and successor lifetimes, and existing receipt in the committing
transaction. The prior version is retained for provenance and inspection
shows a supersedes link on the new visible head. The consent owner can
withdraw before or after use with `withdraw_correction`. Before use this
tombstones the new consent ID. After use the successor is revoked and the
superseded content stays excluded. The inner image uses `correction_records`
once a correction commits so incompatible readers refuse. The deployed
consent importer still needs its independently admitted issuer.

### Capture typed scoped memory

The consent import owner uses `SqliteAuthorityWriter::admit_capture` for an
independently consented first revision. The candidate contains the exact source
document as `text`, a content-bound consent that names its `record_kind`, and the retention deadline. The document's
SHA-256 must match both the consented content and its published M7 evidence.
A decision supplies `kind`, `rationale`, `affected_artifacts`,
`reported_approval` and `evidence`. An experience supplies `kind`,
`observation`, `outcome`, `reported_by` and `evidence`. Each cites one to
32 distinct published evidence digests. Approval and observation labels
describe the source report and carry advisory authority only.

Five additional kinds use the same consent admission, evidence and steward transaction.

| Record kind | Fields in the cited source document, in addition to `kind` and `evidence` |
|---|---|
| `preference` | `preference` and `subject_id` matching the independently admitted consent |
| `tool_outcome` | `tool` and `outcome` |
| `evidence_observation` | `observation` and `reported_by` (`tool`, `user` or `independent_observer`) |
| `architecture_constraint` | `constraint`, `owner` and `version` |
| `session_note` | `session_id` and `note` |

For these five kinds the admitted consent must name the source-reported
`knowledge_class` (`fact`, `claim` or `low_confidence_inference`). An
inference also requires a source-reported `confidence_basis_points`.
Existing decision and experience documents without a class display as claims.
The inspection and graph APIs report the class as advisory metadata.

The consent importer configures its session-note lifetime in seconds with
`SqliteAuthorityWriter::with_session_note_limit`. New session-note admission
requires a configured limit and an expiry within that interval from the
source observation. The installed management service checks its own
`WRIT_RECALL_SESSION_NOTE_LIMIT_SECONDS` setting on preview and commit. A
missing setting disables new session-note writes. Retention ends at or before consent expiry. A correction
preserves the session identifier and cannot extend those deadlines. An exact
previously admitted receipt remains replayable under a changed admission limit.

The scoped Memory steward calls `memory.capture` with `memory_id`,
`admission_id`, `record` and `preview: true`. Commit uses the same record,
`preview: false`, the returned `expected_revision`, `head_revision` of zero
and `evidence_sha256`, a unique `idempotency_key`, and the confirmation
`capture ID`. The service holds the active M7 catalog, its primary source
observation and every cited digest through the Recall transaction. It also
rechecks the scoped steward, consent lifetime and retained deadline. List
and graph views show the type. Inspection shows cited evidence without
returning the consented text. The original capture actor, source commitment,
time and receipt identities remain in the payload-free capture history.

`withdraw_capture` lets the consent owner withdraw a staged or published
record. The existing correction, archive, deletion and retention operations
handle captured lineages. A correction keeps the record type and verifies
its new source and citations. A deployed consent issuer and its independent
admission remain prerequisites for installed capture.

The local management operation `memory.graph` accepts a scoped Viewer request
with `memory_id`, optional `depth` (default 2, range 0 to 200) and optional
`limit` (default and maximum 200 nodes). It returns the visible identifiers and
revision intervals, authenticated relationship provenance, the projection
digest, and a truncation flag. Every returned head includes its authoritative
origin, evidence digest and observation time, sourced confidence (null when
unreported), consent and retention deadline from the same SQLite snapshot.
The graph view omits text and caps verified edge traversal at 400. Follow
an identifier with `memory.inspect` for its correction lineage.

The service reads the configured `WRIT_RECALL_NEO4J_AUTHORITY` (host and
port), `WRIT_RECALL_NEO4J_USER`, a trusted certificate in DER format from
`WRIT_RECALL_NEO4J_ROOT_DER`, and the exact credential bytes from
`WRIT_RECALL_NEO4J_PASSWORD_FILE` (no trailing newline). Deployment supplies
the graph read account and service-owned files. Requests cannot select these
values. The authenticated Query API has a two-second network deadline. The
graph port reads projected topology and then checks the authoritative scope,
store generation, revision, each visible head and its edges in SQLite. The
service pins the Viewer grant, rechecks credential validity, and refuses when
a returned visibility interval expires before it finishes.

For conventional verification, run the opt-in `memory_graph` integration
test in `m9/management` against an isolated loopback test database with HTTP
and HTTPS enabled. Set the four TLS settings above for its Reader and the
existing `WRIT_M8_NEO4J_PORT` and `WRIT_M8_NEO4J_PASSWORD_FILE` for schema
setup and publication. The test invokes the normal managed command. The
deployed account, certificate management, graph recovery, and independent
observations retain their existing acceptance requirements.

### Reconcile Recall and its graph after committed source erasure

The trusted source reconciliation worker invokes the Recall owner with its
configured knowledge journal, Recall store, scope, generation and state limit.
Only the purge identifier comes from the source job.

```sh
python3 -B m8/reconcile_source.py "$knowledge_policy" "$recall_db" "$tenant" "$project" \
    "$recall_generation" "$max_state_bytes" "$purge_id"
```

The worker holds a read transaction on the source owner's rollback-journal
database while committing the marks and a replay receipt in Recall. The owner
publishes one completed row in `knowledge_purge_receipts` and its
`knowledge_purge_members` atomically after content erasure. The receipt binds
the scope, source, purge ID, before/after checkpoints, generation and commit
time. Each membership carries the exact observation source, digest and
whether that digest lost its last source. A matching origin or a typed
citation to an exclusive removed digest marks the affected memory revision
`needs_review`. Unrelated revisions and citations with surviving provenance
remain available with their existing status. Inspection, listing and scoped
graph metadata display the mark under the normal consent and retention rules.

The same Recall transaction removes relationships whose source and content
digest match an erased membership and whose observation time falls at or
before the purge. A retained digest of each source/digest pair and its time
bound prevents a delayed native or Python import from restoring that edge.
Edges independently supported by another source survive. Memory nodes retain
their consent, content and review marks. An earlier review-only receipt can
be upgraded by retrying its original purge ID. Its earlier audit evidence
and operation result remain available.

The installed reconciliation worker can also publish the replacement
projection and verify its retained topology. Run the following using the
source and Recall owner's configured databases, scope, generation, Python
and module directory. The writer uses separate
`WRIT_RECONCILIATION_NEO4J_AUTHORITY`, `WRIT_RECONCILIATION_NEO4J_ROOT_DER`,
`WRIT_RECONCILIATION_NEO4J_USER` and
`WRIT_RECONCILIATION_NEO4J_PASSWORD_FILE` settings. Its private credential
belongs to the source reconciliation service. The job reads the existing
graph schema under the same verified TLS requirements as management.

```sh
writ-manage-local reconcile-source-graph "$purge_id" < "$owner_graph_job"
```

The JSON job supplies the target Recall `expected_revision`, the effective
`observed_at`, and independently retained `previous_revision`,
`previous_observed_at` and `previous_digest` for this scope's graph.
Use the committed Recall receipt revision or a later verified revision
that includes it. The observation time must reach the source purge time.
On success the command returns the source job, Recall receipt and retained
graph digest. A missing purge, stale authority revision, failed publication
or mismatched readback leaves the graph job unacknowledged. On restart,
repeat the same job and retain its exact receipt.

Source eligibility, erasure of every retained knowledge copy and surviving
security-decision references remain under their respective owners.
