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

Edges pin both endpoint revisions and their own evidence reference. The
deterministic traversal limits depth, returned nodes and inspected edges.
Contradiction is an explicit relation. The model supplies provenance and
observations for development fixtures. Production identity, catalog digest
resolution, Neo4j isolation, durable deletion and independent evidence
verification require their milestone integration gates.

The synthetic traversal's truncation flag describes the candidate scan budget.
Production review must account for same-scope edges withheld by consent,
retention or revision checks before exposing a truncation signal to callers.
