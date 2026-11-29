# M12 V1 migration dry-run fixtures

This pure fixture applies the verified V1-to-V2 migration contract to a narrow synthetic JSON projection of the reviewed export. The caller provides an expected V1 commit, export SHA-256 and explicit tenant/project. The fixture classifies doctrine as advisory, enforcement metadata as quarantined, approval phrases as archival, and prior decisions as requiring review. It rejects unexpected fields, duplicate identities and unresolved edges. Relationships touching held material require review. Output contains source binding, scope, dispositions and lineage identifiers. [Migration contract](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/migration/v1-to-v2.md) · [Data model and import requirements](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/architecture/data-model.md)

Run from the workspace root.

```sh
python3 -B -m unittest discover -s m12/migration-fixtures -v
```

The fixture processes synthetic bytes and has no storage writer, Cypher executor, effect, approval or deployment API. Actual export review, scoped import receipts, dual comparison, signed release provenance, rehearsal, owner sign-off and rollback qualification remain separate M12 work.

## Release evidence inventory

The release-evidence fixture binds the delivery-governance artifact categories
to an exact source commit, build digest and deployment profile. Each category
has one nonempty byte stream in this fixture. Verification compares canonical
manifest bytes and content digests against a separate expected candidate
and manifest digest. [Master plan and delivery governance](../../docs/implementation/MASTER-IMPLEMENTATION-PLAN.md#13-delivery-governance)

An inventory pass establishes fixture byte integrity and completeness of the
listed categories. Artifact meaning, actual rollback rehearsal, signed owner
sign-off, independent findings, and production eligibility require the
existing release gates. The fixture has no signing or deployment API.

## Reconciliation and rollback fixture

`reconcile_export` validates the export again before comparing it with a
disposable V2 record projection. The report contains proposed additions, exact
replays, both sides of each lineage conflict, and V2-only rows. Lineage binds the
legacy identity to scope, source commit, export digest and transformed
disposition for both nodes and relationships. Replay is exact to one export.
A different export digest for an existing identity is a conflict even if its
disposition matches. A conflict makes all additions informational and
suppresses the inverse for the batch. For a
conflict-free batch, the inverse lists only new rows with their full expected
lineage in reverse order. A rollback executor must compare that lineage against current state before
removing a row. Relationships are added after their endpoints and listed
before them in the inverse. `prepare_rollback` binds an independently pinned
synthetic import receipt to the full reconciliation and checks exact creation
receipt and lineage on every current row it would remove. Dependent rows
created after import can block removal. The result is an ordered,
read-only set of preconditions. The immutable `apply_rollback` model rechecks those preconditions against
one state and returns the removals and committed rollback receipt together.
Replay identifies the exact import and reviewed comparison and preserves
rows created by later imports. A conflicting receipt or an incoming edge
from a later import prevents a new rollback. The durable executor still
needs equivalent transaction and receipt-discovery behavior across
process restart.

The [legacy approval recovery design](LEGACY-APPROVAL-RECOVERY.md) covers
CO-M4X-04 and the exact records that must survive a collision recovery.

## Cargo input BOM fixture

`cargo_input_bom` produces canonical unsigned JSON for an independently pinned
Cargo lockfile digest, candidate source and build digest, build profile,
toolchain version, and target. It checks registry checksums and Git commit pins and includes
source-identified package versions in deterministic order.
`verify_cargo_input_bom` compares an independently pinned BOM digest and
reproduces the expected bytes. Cargo.lock describes the entire dependency
resolution. A target-specific shipped SBOM also needs the actual feature
graph, native and installation dependencies, license disposition and signed
release provenance.
