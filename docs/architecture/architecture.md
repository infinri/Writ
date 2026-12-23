# Writ V2 system architecture

## Running a declarative package

1. A scoped contract owner publishes the artifact schema. An authorized publisher signs the package envelope that identifies the schema.
2. The pack owner verifies the envelope, installs the immutable version and enables it. The management client sends requests to the responsible owner.
3. A run names a package version, workflow and run ID. The current execution profile accepts the ordered steps `knowledge.search` and `record`. A knowledge reader supplies evidence in the authorized scope.
4. The owner checks the JSON artifact against the published schema, commits the receipt and serves it on scoped readback. In the workshop the reader searches one caller-selected document. A governed installation must supply its own trusted identities and knowledge policy.


```mermaid
flowchart TD
    A["Publish schema and sign package"] --> B["Verify and enable package"]
    B --> C["Caller requests a run"]
    C --> D["Search authorized evidence"]
    D --> E["Check output against schema"]
    E --> F["Record receipt"]
    F --> G["Read result within scope"]
```

[Package tutorial](../../m11/README.md) · [Execution and receipt implementation](../../m6/management/src/pack_registry/execution.rs)

## Governed effects

The Rust kernel evaluates normalized actions using verified inputs and produces decisions and state transitions. The service and broker own I/O. For governed effects, the broker checks authorization at use, records the effect attempt and tracks its outcome. Human approval binds to the specific request and can be consumed only under its recorded conditions. The package workflow above has no effectful tool step. [Execution protocol](execution-and-state.md) · [Authorization and approvals](authorization-and-approvals.md) · [Trusted runtime decision](../decisions/ADR-0002-runtime-bakeoff.md)


```mermaid
flowchart TD
    A["Host or agent proposes action"] --> B["Verify identity and request"]
    B --> C{"Rust policy kernel"}
    C -->|"Denied or invalid"| N["Refuse: no effect"]
    C -->|"Approval needed"| H["Authenticated human decision"]
    H -->|"Not granted"| N
    H -->|"Granted for this action"| R["Broker rechecks authorization"]
    C -->|"Allowed"| R
    R -->|"Invalid or expired"| N
    R -->|"Valid"| X["Execute permitted effect"]
    X --> L["Record observed outcome"]
    N --> L
```

Host coverage depends on which actions a configured adapter and execution environment can actually mediate. The containment matrix distinguishes implemented cases from outstanding live qualification. [Host contracts](../../m5/host-contracts/README.md) · [Containment qualification](../implementation/M5A-SME-QUALIFICATION.md)

## Knowledge and storage

The operational ledger owns durable service state, approvals and receipts. Recall has a separate authority for scoped revisions, consent and retention. A graph projection can suggest related records. The read path rechecks their visibility against the authoritative snapshot. Suggestions and retrieved text cannot authorize an effect. [Storage model](data-model.md) · [Recall storage contract](../../m8/STORAGE-CONTRACT.md)


```mermaid
flowchart TD
    Q["Scoped evidence request"] --> A["Evidence catalog and Recall"]
    A --> B["Graph suggests related records"]
    B --> C["Check visibility in authoritative snapshot"]
    C --> D["Return authorized evidence"]
    D --> E["Agent may use evidence as guidance"]
    P["Policy registry and verified state"] --> K["Independent authorization"]
    E -.->|"May propose an action"| K
```

The graph suggests what might be relevant, while the policy authority decides what is allowed. Neither a graph relationship nor retrieved text is an authorization credential.

## Deployment and future work

The source installer provides a local Linux development build. PostgreSQL and Neo4j have implementation and integration work with separate deployment gates. Core's declarative package profile runs without a model loop. Model-driven package orchestration, executable plugins and distributed scheduling remain deferred. [Component map](repository-layout.md) · [Model integration](model-agnostic-runtime.md) · [Stable release criteria](../implementation/V2-PUBLIC-DEVELOPMENT.md)
