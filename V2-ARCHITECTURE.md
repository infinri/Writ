# Writ V2 Core architecture

Experimental Core runs a signed declarative package within a tenant and project. Its current workflow retrieves scoped evidence and records a schema-checked JSON artifact. The workshop demonstrates this path with disposable identities. [Install Core](docs/getting-started/install.md) · [Run a custom package](m11/README.md)

The Rust kernel computes decisions and state transitions. The broker mediates governed effects and records their outcomes. A package declares the work it requests. Credentials, publisher trust, knowledge access and approval come from their respective owners. Retrieved documents and model output carry no authority.

## Separation of responsibilities

In the integrated design, external hosts own the agent loop. Writ owns the independent decision and controlled execution boundary. Knowledge informs proposals, and recorded evidence supports review.

```mermaid
flowchart TD
    A["External agent or workflow"] --> B["Writ policy kernel"]
    C["Scoped knowledge and Recall"] -->|"Advisory evidence"| A
    P["Trusted policy and state"] --> B
    B --> D["Broker checks action at use"]
    H["Human approval when required"] --> D
    D --> E["Controlled effect or refusal"]
    E --> F["Durable outcome and receipts"]
```

- [System architecture](docs/architecture/architecture.md) traces the execution and evidence paths.
- [Repository structure](docs/architecture/repository-layout.md) maps the components to their source and tests.
- [Security invariants](docs/security/invariants.md) define the required behavior at each trust boundary.
- [Release criteria](docs/implementation/V2-PUBLIC-DEVELOPMENT.md) identify the open qualification gates for supported hosts, containment and stable distributions.

The broader design includes external agent hosts and model-driven workflows. Managed package loops, executable plugins and distributed scheduling are deferred. The domain examples for coding, research and review are unsigned design fixtures. [Pack design fixtures](docs/packs/README.md) · [Model architecture](docs/architecture/model-agnostic-runtime.md)
