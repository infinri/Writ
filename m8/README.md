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
