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
and traversal budgets into the backend. On a reported backend outage, the
advisory caller receives an explicit unavailable status with no results or
cached fallback. Production identity, catalog digest
resolution, Neo4j isolation, durable deletion and independent evidence
verification require their milestone integration gates.

The synthetic traversal's truncation flag describes the candidate scan budget.
Production review must account for same-scope edges withheld by consent,
retention or revision checks before exposing a truncation signal to callers.
