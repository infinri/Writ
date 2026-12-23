# V2 repository structure and ownership

## Root Rust workspace

The root manifest lists twelve members. The service brings together the decision kernel, broker and local ledger. The MCP shim is a development-only member. [Cargo workspace](../../Cargo.toml)

| Source | Responsibility |
| --- | --- |
| [kernel](../../kernel/) | Decision evaluation and state transitions. |
| [broker](../../broker/), [fs-effects](../../fs-effects/), [containment](../../containment/) | Authorization at the effect boundary, filesystem effects and contained execution. |
| [persistence/sqlite](../../persistence/sqlite/) | Durable local ledger. |
| [approval](../../approval/), [approval-server](../../approval-server/), [keys](../../keys/) | Approval verification, browser approval entry point and key handling. |
| [service](../../service/), [rpc](../../rpc/), [hostsys](../../hostsys/) | Native service, framed local protocol and OS integration. |
| [m5/mcp-shim](../../m5/mcp-shim/) | Development MCP shim and its declared coverage. |

## Packages, operators and integration work

The milestone directories contain separately built tools, component source, fixtures and evidence. Their READMEs describe the applicable profiles.

| Source | Start here for |
| --- | --- |
| [M5 host contracts](../../m5/host-contracts/README.md), [model contracts](../../m5/model-contracts/README.md) | Host observations, model adapters and the scope of integration tests. |
| [M6 management](../../m6/management/README.md), [M6 publication](../../m6/publication/README.md) | Contract and package lifecycle owners, signed policy publication. |
| [M7 evidence catalog](../../m7/evidence-catalog/README.md), [M8 Recall](../../m8/README.md) | Scoped evidence retrieval, durable memory and graph projections. |
| [M9 management](../../m9/management/README.md), [M10 PostgreSQL](../../m10/postgres/README.md) | Local management client and owner integration, PostgreSQL schema and coordination. |
| [M11 workshop](../../m11/README.md), [source installer](../../scripts/install-v2-core.sh) | Runnable package example and Linux developer installation. |
| [M12 delivery and migration](../../m12/migration-fixtures/README.md) | Native distribution assembly, migration and rollback evidence. |

## Contracts and provenance

[Contracts](../contracts/README.md) identify published schemas and design fixtures. [ADRs](../decisions/) record decisions and their scope. The [M0 reference harness](../../m0/), [M1 Rust and Go bake-off](../../m1/) and [V1 baseline audit](../audit/V1-ARCHITECTURE-BASELINE.md) preserve comparison and migration inputs. The V1 guides, ADRs, pressure-run transcripts and demo are maintained on [release/1.x](https://github.com/infinri/Writ/tree/release/1.x). The [compatibility fixture revision](../../scripts/v1-docs-revision) preserves the documentation used by candidate plugin tests. The [M0 corpus manifest](../audit/m0/v1-corpus-manifest.json) identifies the separate migration input.
