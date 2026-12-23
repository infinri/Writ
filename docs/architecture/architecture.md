# Writ V2 system architecture

## Running a declarative package

1. A scoped contract owner publishes the artifact schema. An authorized publisher signs the package envelope that identifies the schema.
2. The pack owner verifies the envelope, installs the immutable version and enables it. The management client sends requests to the responsible owner.
3. A run names a package version, workflow and run ID. The current execution profile accepts the ordered steps `knowledge.search` and `record`. A knowledge reader supplies evidence in the authorized scope.
4. The owner checks the JSON artifact against the published schema, commits the receipt and serves it on scoped readback. In the workshop the reader searches one caller-selected document. A governed installation must supply its own trusted identities and knowledge policy.

[Package tutorial](../../m11/README.md) · [Execution and receipt implementation](../../m6/management/src/pack_registry/execution.rs)

## Governed effects

The Rust kernel evaluates normalized actions using verified inputs and produces decisions and state transitions. The service and broker own I/O. For governed effects, the broker checks authorization at use, records the effect attempt and tracks its outcome. Human approval binds to the specific request and can be consumed only under its recorded conditions. The package workflow above has no effectful tool step. [Execution protocol](execution-and-state.md) · [Authorization and approvals](authorization-and-approvals.md) · [Trusted runtime decision](../decisions/ADR-0002-runtime-bakeoff.md)

Host coverage depends on which actions a configured adapter and execution environment can actually mediate. The containment matrix distinguishes implemented cases from outstanding live qualification. [Host contracts](../../m5/host-contracts/README.md) · [Containment qualification](../implementation/M5A-SME-QUALIFICATION.md)

## Knowledge and storage

The operational ledger owns durable service state, approvals and receipts. Recall has a separate authority for scoped revisions, consent and retention. A graph projection can suggest related records. The read path rechecks their visibility against the authoritative snapshot. Suggestions and retrieved text cannot authorize an effect. [Storage model](data-model.md) · [Recall storage contract](../../m8/STORAGE-CONTRACT.md)

## Deployment and future work

The source installer provides a local Linux development build. PostgreSQL and Neo4j have implementation and integration work with separate deployment gates. Core's declarative package profile runs without a model loop. Model-driven package orchestration, executable plugins and distributed scheduling remain deferred. [Component map](repository-layout.md) · [Model integration](model-agnostic-runtime.md) · [Stable release criteria](../implementation/V2-PUBLIC-DEVELOPMENT.md)
