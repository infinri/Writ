# Writ V2 Core documentation

<img class="writ-hero" src="branding/writ-v2-hero.webp" width="1774" height="887" alt="Hooded librarian retrieves knowledge, gatekeeper verifies evidence from a requester, and archivist records outcomes beneath Infinri banners.">

**The agent proposes. Writ governs. Evidence determines acceptance.**

Writ is an experimental, open-source governance and execution platform for AI agents and automated workflows. [Explore Writ's capabilities and quickstart](../README.md) · [Infinri](https://infinri.com/).

## Writ at a glance

Writ separates the information an agent receives from the authority to act on it. In an integrated governed deployment, an agent can propose work, but cannot grant itself approval or declare an unverified outcome accepted.

```mermaid
flowchart TD
    A["Person or AI requests work"] --> B["Retrieve relevant evidence"]
    B --> C["Propose an action"]
    C --> D{"Independent policy check"}
    D -->|"Blocked"| E["Stop and explain"]
    D -->|"Approval required"| H["Ask an authorized human"]
    H -->|"Rejected"| E
    H -->|"Granted"| F["Recheck exact request"]
    D -->|"Allowed"| F
    F --> G["Controlled execution and evidence"]
    G --> I["Record outcome and receipt"]
```

The diagram describes the governed architecture, not a claim that every host is qualified. The runnable Core workshop uses a narrower search-and-record workflow without model-driven actions. [See both paths in detail](architecture/architecture.md).

## Install and use Core

- Build the experimental Linux service and management client. Choose the optional workshop to try the package lifecycle with disposable identities. [Source installation](getting-started/install.md)
- Customize a package manifest and artifact schema, run a search, and compare the result with the source digest. [Package tutorial](../m11/README.md)
- Look up a command, JSON request, credential or refusal for the local management client, loopback HTTPS gateway or service socket. [CLI and API reference](interfaces/README.md)
- Verify and stage a native delivery, select an offline image, or restore a stopped profile. [Deployment and rollback](operations/deployment.md) · [Incident response and recovery](operations/incident-and-recovery.md)

## Understand the implementation

- Trace a package run through the registry, knowledge reader and result store. Find the code that owns each component. [Architecture overview](../V2-ARCHITECTURE.md) · [Component map](architecture/repository-layout.md)
- Look up wire formats, fixtures and the publication status of individual schema versions. [Versioned contracts](contracts/README.md)
- Review the trust boundaries, security invariants and reporting procedure. [Threat model](security/threat-model.md) · [Invariants](security/invariants.md) · [Report a security issue](../SECURITY.md)

## Design, qualification and history

The runnable package profile supports an ordered search and record workflow. Managed model loops, executable plugins and distributed scheduling remain planned or deferred. The domain manifests illustrate proposed packages. [Package profile](../m11/README.md#shared-m11-scope) · [Design fixtures](packs/README.md)

Stable release acceptance depends on the selected deployment profile. Use the qualification table to find what has been exercised, which live checks remain, and the evidence for each claim. The implementation plan, ADRs and evidence record the scope of earlier decisions and test runs. [Release criteria](implementation/V2-PUBLIC-DEVELOPMENT.md) · [Qualification by profile](security/qualification.md) · [Plan](implementation/MASTER-IMPLEMENTATION-PLAN.md) · [Decisions](decisions/) · [Test evidence](implementation/TEST-EVIDENCE.md)

For V1 migration work, start with the baseline inventory and its source provenance. [Migration guide](migration/v1-to-v2.md) · [V1 baseline](audit/V1-ARCHITECTURE-BASELINE.md) · [M0 audit](audit/m0/SUMMARY.md)

For topic branches, component ownership and the local documentation checks, see the [contributor guide](../CONTRIBUTING.md).
