# Writ V2 Core documentation

## Install and use Core

- Build the experimental Linux service and management client. Choose the optional workshop to try the package lifecycle with disposable identities. [Source installation](getting-started/install.md)
- Customize a package manifest and artifact schema, run a search, and compare the result with the source digest. [Package tutorial](../m11/README.md)
- Configure the installed management client and the owners it calls. [Management guide](../m9/management/README.md)

## Understand the implementation

- Trace a package run through the registry, knowledge reader and result store. Find the code that owns each component. [Architecture overview](../V2-ARCHITECTURE.md) · [Component map](architecture/repository-layout.md)
- Look up wire formats, fixtures and the publication status of individual schema versions. [Versioned contracts](contracts/README.md)
- Review the trust boundaries, security invariants and reporting procedure. [Threat model](security/threat-model.md) · [Invariants](security/invariants.md) · [Report a security issue](../SECURITY.md)

## Design, qualification and history

The runnable package profile supports an ordered search and record workflow. Managed model loops, executable plugins and distributed scheduling remain planned or deferred. The domain manifests illustrate proposed packages. [Package profile](../m11/README.md#shared-m11-scope) · [Design fixtures](packs/README.md)

Stable release acceptance depends on the selected deployment profile. Consult the release criteria and host qualification inventory for outstanding trials. The implementation plan, ADRs and evidence record the scope of earlier decisions and test runs. [Release criteria](implementation/V2-PUBLIC-DEVELOPMENT.md) · [Host qualification](implementation/M5A-SME-QUALIFICATION.md) · [Plan](implementation/MASTER-IMPLEMENTATION-PLAN.md) · [Decisions](decisions/) · [Test evidence](implementation/TEST-EVIDENCE.md)

For V1 migration work, start with the baseline inventory and its source provenance. [Migration guide](migration/v1-to-v2.md) · [V1 baseline](audit/V1-ARCHITECTURE-BASELINE.md) · [M0 audit](audit/m0/SUMMARY.md)
