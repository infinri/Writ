# Writ

[![Writ V2: hooded librarian retrieves knowledge, gatekeeper verifies evidence from a requester, and archivist records outcomes beneath Infinri banners](docs/branding/writ-v2-hero.webp)](https://infinri.github.io/Writ/)

<a class="readme-company-brand" href="https://infinri.com/"><img src="docs/branding/infinri-logo.webp" alt="Infinri" width="74"></a>

**Independent governance and execution authority for AI agents and automated workflows.**

[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![Core: experimental](https://img.shields.io/badge/V2_Core-experimental-orange.svg)](docs/implementation/V2-PUBLIC-DEVELOPMENT.md)
[![Runtime: Rust](https://img.shields.io/badge/runtime-Rust-black.svg)](docs/decisions/ADR-0002-runtime-bakeoff.md)

AI agents can plan, write, analyze and take actions. But an agent that understands an instruction is not necessarily an agent that will follow it. And an agent that says its work is complete has not necessarily proved it.

Writ is an open-source harness designed to move critical decisions outside the model's control. It brings together just-in-time knowledge, independently governed execution, evidence-based acceptance and durable memory.

**The agent proposes. Writ governs. Evidence determines acceptance.**

Built and maintained by Lucio Saldivar at [Infinri](https://infinri.com/about).

[Why Writ?](#why-writ-exists) · [How it works](#how-writ-works) · [Capabilities](#core-capabilities) · [Capability Packs](#capability-packs) · [Try Core](#quickstart) · [Evidence and limits](#evidence-and-limits) · [Documentation](#documentation)

> **V2 Core is experimental.** The public Linux source workshop demonstrates signed packages, authorized retrieval, schema-checked results and durable receipts. The wider policy, broker, approval, execution, Recall and management components have separate implementation and test evidence. Production host coverage, stable release qualification and the full Software Engineer Package remain open. Existing V1 users can continue using the [V1 maintenance line](https://github.com/infinri/Writ/blob/release/1.x/v1/README.md).

## Why Writ exists

AI systems are increasingly asked to do more than answer questions: edit files, operate tools, make recommendations, coordinate work and handle sensitive information.

Instructions are useful, but they are not an independent source of authority. A model may forget them after a long session, misunderstand which rules apply, or claim that a requirement has been met without sufficient evidence.

Instead of putting every responsibility into the model's context, Writ separates three questions:

| When an AI agent works... | Writ's approach |
| --- | --- |
| What information should it have? | Retrieve relevant evidence within its authorized scope. |
| Who decides what it can do? | Apply explicit policy through a deterministic decision authority. |
| What proves the work is acceptable? | Require the evidence and independent checks specified for a protected transition. |
| What if a request changes after approval? | Bind authority to the actual operation, version, state and lifetime. |
| What if execution is interrupted? | Record dispatch and outcomes independently, recover committed results and reconcile uncertainty. |
| What should survive the session? | Preserve scoped knowledge, decisions and receipts under consent and retention rules. |

Writ borrows a principle from authoritative multiplayer game servers: a client can request an action, but the server decides whether the request is valid. The analogy is about ownership of decisions, not a claim that every external AI tool is already mediated by Writ.

### Context, enforcement and continuity

| Pillar | What it means | Why it matters |
| --- | --- | --- |
| **Context** | Just-in-time knowledge, relevant source retrieval, provenance and scoped evidence. | Reduce dependence on large, repetitive instructions and make the information behind a result inspectable. |
| **Enforcement** | Deterministic authorization, brokered effects, human approvals and evidence-based acceptance. | Treat binding requirements as executable checks on covered paths, not suggestions a model may ignore. |
| **Continuity** | Durable Recall, versioned memories, relationships and operational records. | Carry decisions and their context forward without treating a model's conversation history as authoritative state. |

The three pillars are independent but complementary. Retrieved guidance never grants permission. A remembered decision never replaces current authorization. A receipt records a particular outcome; it does not certify that the underlying work is universally correct.

## Start here

| I want to... | Start with |
| --- | --- |
| Understand the concept without installing anything | [An illustrative governed operation](#governance-in-action) and [what Writ is and is not](#where-writ-fits). |
| Try the experimental platform | [Source quickstart](#quickstart). No model API key is needed for the catalog workshop. |
| Build a custom package | [Package authoring tutorial](m11/README.md) and [manifest contract](docs/contracts/capability-pack.schema.json). |
| Integrate an existing agent or service | [Host adapter architecture](docs/architecture/host-adapters.md) and [CLI/API reference](docs/interfaces/README.md). |
| Operate a governed deployment | [Control Center](docs/control-center/README.md), [deployment](docs/operations/deployment.md) and [qualification](docs/security/qualification.md). |
| Inspect the engineering or contribute | [Architecture](V2-ARCHITECTURE.md), [test evidence](docs/implementation/TEST-EVIDENCE.md), [contributor guide](CONTRIBUTING.md). |
| Continue using Writ with Claude Code | [V1 installation and plugin guide](https://github.com/infinri/Writ/blob/release/1.x/v1/README.md). |

## How Writ works

Writ V2 separates domain logic, AI reasoning, independent authority and operational state. The Rust policy kernel determines decisions using typed inputs and explicit trusted state. The broker owns use-time authorization and the lifecycle of controlled effects. Neither depends on a model declaring an operation safe.

There are two distinct execution journeys.

### 1. The public package workshop

```mermaid
flowchart LR
    A["Package author"] --> B["Signed package and published schema"]
    B --> C["Scoped package registry"]
    U["Caller"] --> C
    C --> D["Authorized knowledge reader"]
    S["Selected source"] --> D
    D --> E["Schema-checked artifact"]
    E --> F["Durable run receipt"]
    F --> R["Scoped result readback"]
```

A caller selects a package version and workflow. The runner searches an authorized source, validates the result against the declared artifact schema and commits a receipt. Repeating the same request and run identity retrieves the earlier result. A materially changed request under the same identity is refused.

This is the runnable experimental experience available from the repository today.

### 2. Governed operations in an integrated deployment

```mermaid
flowchart TD
    A["AI agent or external host"] --> B["Authenticated host adapter"]
    B --> K["Deterministic policy kernel"]
    P["Published policy and trusted state"] --> K
    K --> Q["Broker: revalidate and reserve"]
    H["Authenticated human authority"] --> Q
    V["Trusted evaluator evidence"] --> Q
    Q -->|"Eligible operation"| X["Controlled effect or protected transition"]
    Q -->|"Not eligible"| N["Refusal or unresolved requirement"]
    X --> L["Operational ledger and outcome"]
    N --> L
    M["Control Center / CLI / API"] --> O["Scoped administrative owners"]
    O --> P
    O --> H
    L --> M
```

The governed path is an integration architecture backed by component implementations. Its protection applies to operations actually mediated by the configured host and effect adapter, not to arbitrary external agent activity. The public package workshop does not execute the effectful or human-gated path.

The [architecture guide](docs/architecture/architecture.md) traces both paths. See [execution and state](docs/architecture/execution-and-state.md), [authorization and approvals](docs/architecture/authorization-and-approvals.md) and the [component map](docs/architecture/repository-layout.md) for implementation details.

### Governance in action

Imagine an agent requests promotion of a completed work artifact. The selected policy requires independent mechanical evidence and a human signoff.

1. The host submits a normalized request under an authenticated scope.
2. The kernel determines whether the action is eligible under the selected policy.
3. The agent reports that its checks passed. Its assertion alone does not satisfy a mandatory criterion.
4. The broker checks the registered evaluator's authenticated result, its artifact and policy bindings, and current eligibility. Where required, it also checks a separately authenticated human signoff.
5. If evidence is missing, stale or ineligible, the protected transition does not advance.
6. Once the applicable criteria are satisfied, the broker commits the eligible transition and its receipt.

If a process dies after dispatching an external effect, the broker distinguishes a recorded intention from a confirmed outcome. It does not invent a successful result to resolve a timeout.

This is an illustrative scenario using the implemented protected-transition design, not a demonstration of a released Software Engineer Package. See [acceptance gate integrity](docs/architecture/acceptance-gate-integrity.md) and [broker verification evidence](docs/implementation/M3-08-CLOSURE-MAP.md).

## Core capabilities

The inventory below distinguishes **Workshop** (the public source-based journey), **Component** (implemented machinery with bounded tests or integration evidence; requires its stated deployment inputs), and **Design** (not a shipped runtime capability). These labels are not production certifications.

| Area | Capabilities | Availability and details |
| --- | --- | --- |
| Package authoring | Declarative manifests, custom tasks and schemas; signed registration, selection and immutable version history; search-and-record workflow; caller-bound results and conflict-safe retries. | Workshop; broader lifecycle through configured owners. [Package guide](m11/README.md) |
| Policy and authorization | Typed decisions, scope, explicit forbids and default denial of uncovered capabilities; signed publication, validation, comparison, selection, rollback and rule coverage. | Component. [Kernel](kernel/src/lib.rs) · [Policy compiler](m6/compiler/README.md) · [Publication](m6/publication/README.md) |
| Brokered execution | Use-time authorization, transactional reservation, scoped permits, grant consumption, dispatch tracking, idempotency, crash recovery and effect reconciliation. | Component. [Broker](broker/src/execute.rs) · [Local ledger](persistence/sqlite/src/lib.rs) |
| Human authority | Scoped enrollment, passkey/WebAuthn ceremonies, approval, denial, expiry, revocation, role changes, signoff and governed waivers. | Component; real identity and channel qualification required. [Approval interfaces](docs/implementation/M4-INTERFACES.md) · [Waivers](m6/waivers/README.md) |
| Independent acceptance | Registered evaluators, authenticated mechanical evidence, human criteria, exact-revision acceptance, protected promotion and development quorum profiles. | Component; published contract versions have distinct maturity. [Evaluator guide](m6/evaluators/README.md) · [Contracts](docs/contracts/README.md) |
| Host and containment | Typed service ingress, host normalization, controlled evaluator execution, constrained Linux job launcher and registered create-only filesystem effect adapter. | Component; host coverage and isolated qualification are open. [Host contracts](m5/host-contracts/README.md) · [Qualification](docs/security/qualification.md) |
| Knowledge | Source admission, content-addressed evidence, scoped catalogs, bounded BM25 and phrase reranking, abstention, versioned generations, refresh, rollback and retirement. | Workshop uses a one-document reader; wider catalog is a component. [Evidence catalog](m7/evidence-catalog/README.md) · [Retrieval harness](m7/retrieval-harness/README.md) |
| Recall and graph | Typed memories, scoped visibility, provenance, revisions, consent, retention, contradiction and supersession; bounded graph traversal and optional Neo4j projection. | Component; live store custody, erasure and restore qualification are separate. [Recall](m8/README.md) · [Storage contract](m8/STORAGE-CONTRACT.md) |
| Management | Scoped management CLI, HTTPS gateway and browser views; preview and commit owner mutations; policy, contract, package, identity, knowledge, memory and audit operations. | Component; installed owners and trust configuration required. [Interfaces](docs/interfaces/README.md) · [Control Center](docs/control-center/README.md) |
| Operations | Decision explanations, receipts, scoped audit export, health, metrics, best-effort trace export, backup and recovery staging. | Component. [Management](m9/README.md) · [Observability](docs/architecture/observability.md) |
| Enterprise | Tenant/project scoping; fenced PostgreSQL transactions, workflow and approval state, migration and recovery; external OIDC identity review path. | Component; enterprise admission and operational qualification remain open. [PostgreSQL](m10/postgres/README.md) · [Enterprise readiness](docs/security/ENTERPRISE-READINESS.md) |
| Interoperability | Host and provider contracts, MCP candidate shim, external-host fixtures, bounded provider interactions. | Component/fixtures, not universal host or provider support. [Model contracts](m5/model-contracts/README.md) · [MCP shim](m5/mcp-shim) |
| General orchestration | Managed model loop, executable plugins, distributed scheduling and broader domain workflow execution. | Design/deferred for the current public profile. [Orchestration](docs/architecture/agent-orchestration.md) |

### Knowledge and memory are not permissions

Writ's evidence catalog and Recall serve different purposes from its authority ledger. Evidence retrieval can rank admitted sources, cite their identities and abstain when relevance is inadequate. Recall can preserve preferences, architecture constraints, decisions and observations under current access rules. Neo4j can project relationships for bounded exploration, but the authoritative read path still checks visibility.

This separation lets local policy decisions operate without inference, a network call or a graph lookup. It also prevents a retrieved instruction or remembered decision from becoming an authorization grant.

## Capability Packs

A Capability Pack is a versioned declaration of a domain's vocabulary and workflow requirements. Its manifest can describe task types, workflow steps, required tools, artifact contracts, evaluator references, memory and limits. The runtime must support each requested capability; a manifest cannot grant itself permission or create a trusted evaluator.

```mermaid
flowchart TD
    S["Software engineering"]
    R["Research and investigation"]
    B["Business or security workflows"]
    C["Catalog example (runnable)"]
    S --> P["Capability Pack contracts"]
    R --> P
    B --> P
    C --> P
    P --> W["Writ Core: scope, policy, evidence, state"]
```

| Potential application | What a domain author might define |
| --- | --- |
| Software engineering | Require test evidence and independent review before promoting a change. |
| Research | Bind findings to admitted source material and explicitly defined review criteria. |
| Cybersecurity | Verify remediation evidence before closing a finding. |
| Business automation | Require scoped authorization and human approval for sensitive operations. |
| Document processing | Produce structured records checked against a published artifact contract. |

The catalog lookup is the demonstrated runnable package. Software engineering, research and review manifests are design examples; the other applications are illustrative, not downloadable turnkey packs. The public runner supports ordered `knowledge.search` and `record` only. It does not run arbitrary tool code, model loops or human-gated package steps.

The Software Engineer Package is the next domain workstream: review V1's 468 knowledge records, 288 rules, 1,268 relationships and existing hooks/workflows before selecting what to preserve or simplify. These are historical audit inputs, not an advertised count of active V2 rules.

[Package design and examples](docs/packs/README.md) · [Software engineering design](docs/packs/software-engineering/README.md) · [Author your own package](m11/README.md)

## Control Center

The Control Center is Writ's separate management plane for people who need to understand and operate the system. The implementation includes a local management client, scoped gateway operations and browser views. Its product design organizes administration into six areas:

| Area | Purpose |
| --- | --- |
| Overview | Inspect health, activity, warnings and pending operational needs. |
| Activity and audit | Search events, follow decisions and inspect recorded outcomes. |
| Rules and policies | Review policy, contracts, approval requirements and enforcement coverage. |
| Knowledge and memory | Manage sources and inspect scoped persistent records. |
| Integrations | Inspect hosts, packages and their coverage. |
| Administration | Manage the deployment's admitted identities, configuration and recovery operations. |

These are management responsibilities, not a claim that every navigation journey is production-qualified. Administrative mutations are routed to their responsible owners under scope and authorization. The management plane is not a decision authority or a raw database console, and the kernel does not require the UI.

[Control Center specification](docs/control-center/README.md) · [Management client and owner integration](m9/management/README.md)

## Where Writ fits

| Technology | Primary responsibility | Relationship to Writ |
| --- | --- | --- |
| System prompts and skills | Guide model behavior. | Guidance can complement independently enforced requirements. |
| Hooks | Observe or intercept host events. | Host adapters can normalize events; observation alone does not provide mediation. |
| Sandboxes | Restrict environmental access. | A constrained environment can support a controlled effect boundary. Writ does not replace OS isolation. |
| MCP | Standardize tool/resource interaction. | Protocol compatibility is not authorization; host coverage is separately established. |
| RAG and memory systems | Find and retain information. | Writ adds scope, provenance and lifecycle controls to its own knowledge paths. |
| Agent frameworks | Coordinate reasoning and work. | External hosts can retain model interaction and request governed operations. |
| Observability | Inspect telemetry and activity. | Writ's owner receipts and transactional state serve different purposes from best-effort traces. |

These categories overlap across real projects. The distinction is Writ's particular architecture, not a competitive claim that other software lacks these features.

## What changed from V1?

Writ V1 was a software-engineering integration for Claude Code, built around hooks, Python, a local daemon and a Neo4j rule/decision store. Its lesson was that valuable instructions, workflow checks and persistent decisions should have distinct responsibilities.

V2 makes those responsibilities reusable.

| | V1 | V2 Core |
| --- | --- | --- |
| Integration | Claude Code lifecycle hooks | Typed host/model contracts; per-host qualification |
| Trusted decision path | Hook and daemon checks | Deterministic Rust kernel and transactional broker |
| Domain | Software engineering | Domain-independent contracts and Capability Packs |
| Policy | Fixed hook behavior plus rule guidance | Versioned policy, independent acceptance and controlled activation |
| Continuity | Session records and graph | Operational ledger, evidence catalog and separate Recall authority |
| Delivery | Python distribution/plugin | Experimental Linux source installation; native delivery exercises |
| Administration | Local CLI | Separate management owners, CLI/API and browser components |

V1 remains available on its own maintenance branch. V2 is not a drop-in upgrade of its engineering workflows. [Migration guide](docs/migration/v1-to-v2.md) · [V1 README and historical demo](https://github.com/infinri/Writ/blob/82824dfc6e6ee6dc35b24965f8c5b66c7968fa67/README.md)

## Evidence and limits

### Performance

We selected Rust for the decision kernel and broker after a guarded Rust/Go prototype comparison. The numbers below are retained component observations, not a benchmark of complete production Writ V2, a hardware recommendation or a promised service level.

| Measurement | Retained result | Evidence and workload |
| --- | --- | --- |
| Pure Rust prototype decision p95 | 16.3–16.8 µs | Three guarded runs on Ryzen 9 7940HS, Ubuntu 24.04.3. Go prototype p95 was 38.6–40.0 µs. [M1 scorecard](docs/implementation/M1-08-SCORECARD.md) |
| Rust prototype throughput, peak RSS, median cold start | 32.3–32.8k decisions/s; 2.7–2.9 MB; 0.68–0.75 ms | Same pure-decision prototype experiment; excludes the full service and databases. [M1 scorecard](docs/implementation/M1-08-SCORECARD.md) |
| Durable SQLite prototype approval race | 95.3–100.7 successful operations/s; execute p99 179.7–181.1 ms | Mixed success/refusal workload, 10,000 operations per run. [M1 scorecard](docs/implementation/M1-08-SCORECARD.md) |
| Retrieval pruning, median query p95 | Golden: 162 to 89 µs; held-out: 432 to 265 µs; expansion: 31 to 42 µs | Three interleaved optimized replays, 288 ordered results/statuses unchanged. [Retrieval harness](m7/retrieval-harness/README.md) |
| Verified graph read p95 | 16.126 ms at 1,024 nodes; 136.502 ms at 10,000 nodes | Synthetic chains, warm Neo4j 5.26.32, four-hop reads; not a general graph SLO. [Recall measurements](m8/README.md) |
| PostgreSQL admission replay | 1,528 transactions/s with one client; 2,925/s with eight | PostgreSQL 17.12 same-row adapter workload, 1,000 transactions per client. [PostgreSQL guide](m10/postgres/README.md) |
| Scoped management search | 0.954052 s p95 | Reference workload: 100k audit events, 10k sources, 50k memories. [Control Center](docs/control-center/README.md) |

Retrieval quality is also important. On the frozen golden set, the installed ranking approach returned a relevant top-five hit for 124/132 keyword queries, 12/47 ambiguous queries, 11/14 symptom queries and 11/12 document queries, and abstained for 15/20 negative queries. Ambiguous retrieval and independent representative judges remain open. These figures do not measure agent compliance or code quality.

The recorded CC-SEC-01 PR #23 evaluation found functional equivalence but failed strict latency qualification (4,016 ns loaded median p95 versus a 2,664 ns idle ceiling). Experimental main retains and reports completed latency-only misses; strict release qualification remains required. [Release acceptance](docs/implementation/V2-PUBLIC-DEVELOPMENT.md)

### Security and trust boundaries

Writ distinguishes advice, authorization, acceptance and recorded outcome. A model's output cannot by itself supply mandatory trusted evidence. A signed package cannot elevate its own privileges. The broker checks the applicable policy and scope at use time, and protected transitions require eligible evidence.

This does not make Writ a universal security boundary. A deployment must establish trusted identities, publishers, evaluators, clocks, owners, OS isolation and covered host actions. An observation of an unmediated action is not proof that Writ controlled it; an unresolved external effect remains unresolved until sufficient evidence exists.

The retained test program includes kernel differential/fixture replay, seeded property and mutation tests, concurrency and fault-injection tests, protected publication and acceptance scenarios, browser approval rehearsals, and recovery exercises. Each result applies to its cited source and environment.

[Threat model](docs/security/threat-model.md) · [Invariants](docs/security/invariants.md) · [Qualification](docs/security/qualification.md) · [Test evidence](docs/implementation/TEST-EVIDENCE.md) · [Report vulnerabilities](SECURITY.md)

## Quickstart

The supported public entry point is a source installation on **Linux x86-64 GNU**. It builds locked debug binaries in a new user-owned directory and starts no services. Install the prerequisite build tools listed in the [installation guide](docs/getting-started/install.md): a C compiler/linker, binutils, pkg-config, GNU coreutils, Python 3 (with venv/pip), curl, GnuPG, tar, xz and gzip.

From a fresh checkout, run in Bash. The toolchain scripts provision pinned Rust 1.99.1, historical Go prototype tools and static SQLite 3.54.1 under the configured user toolchain directory. If already provisioned, follow the guide's reuse procedure.

```bash
git clone https://github.com/infinri/Writ.git
cd Writ
bash m1/tools/install-toolchains.sh
bash m1/tools/install-sqlite.sh
. m1/tools/env.sh

work=$(mktemp -d)
python3 -m venv "$work/validator"
"$work/validator/bin/python" -m pip install -r requirements-v2-docs.txt
export WRIT_CONTRACT_PYTHON="$work/validator/bin/python"
scripts/install-v2-core.sh "$work/core" --workshop
```

Run the installed example directly:

```bash
cli="$work/core/bin/writ-pack-workshop"
package="$work/my-package"
state="$work/state"
cp -R "$work/core/share/writ-core/examples/catalog" "$package"

"$cli" register "$state" "$package"
source_file="$package/source.txt"
"$cli" run "$state" sample-pack 1.0.0 lookup-1 locate basalt "$source_file"
"$cli" result "$state" sample-pack 1.0.0 lookup-1
sha256sum "$source_file"
```

**What to expect:** the run and result return the same receipt. Its `artifact.matches` array contains the source digest, prefixed with `sha256:`. Compare it with the local hash. The receipt identifies workflow `locate` and task `catalog.lookup`.

```bash
"$cli" run "$state" sample-pack 1.0.0 lookup-1 locate basalt "$source_file"
"$cli" run "$state" sample-pack 1.0.0 lookup-2 locate tapestry "$source_file"
```

The first command retrieves the original receipt; the second records a new result with an empty matches array. The same run ID with a different query is refused. A new run ID searches again.

The workshop uses disposable identities, test signing material and a fixed clock. It accepts one caller-selected UTF-8 document up to 16 KiB, queries up to 256 UTF-8 bytes and at most 8,192 committed receipts per registry. Do not use workshop identities in production.

Next, [change the task, workflow and artifact schema yourself](m11/README.md). To build without the workshop, or configure live owners, see [installation](docs/getting-started/install.md) and [deployment](docs/operations/deployment.md).

## Development status and roadmap

| Available in the public workshop | Integrated or demonstrated separately | Not yet a stable product claim |
| --- | --- | --- |
| Linux x86-64 source build, signed catalog package, bounded source search, schema validation, run and result readback. | Kernel/broker, policy publication, approval and acceptance, controlled effects, Recall/Neo4j, Control Center, PostgreSQL and native delivery exercises. | General hosted agent integration, production containment, enterprise identity and failover, full managed orchestration, complete Software Engineer Package, stable signed release. |

Native Linux ARM64 packaging has separate exercise evidence. Intel macOS staging and offline compiler exercises do not establish full native service support; no Windows Core quickstart is documented.

Next priorities are to review and build the Software Engineer Package, exercise real user workloads, improve onboarding and complete qualification on named deployment profiles. Independent security and usability review, strict performance acceptance and target-specific dependency clearance remain documented stable-release requirements.

V1 is maintained independently at [release/1.x](https://github.com/infinri/Writ/tree/release/1.x); the `claude-writ` Python distribution is V1, not this V2 installer.

## Documentation

- **Learn:** [Architecture](V2-ARCHITECTURE.md) · [Documentation index](docs/README.md) · [Decision records](docs/decisions/)
- **Build:** [Install Core](docs/getting-started/install.md) · [Package tutorial](m11/README.md) · [Contracts](docs/contracts/README.md)
- **Integrate:** [CLI/API reference](docs/interfaces/README.md) · [Host contracts](m5/host-contracts/README.md) · [Model contracts](m5/model-contracts/README.md)
- **Operate:** [Control Center](docs/control-center/README.md) · [Deployment](docs/operations/deployment.md) · [Incident and recovery](docs/operations/incident-and-recovery.md)
- **Verify:** [Security](SECURITY.md) · [Qualification](docs/security/qualification.md) · [Benchmark and verification plan](docs/testing/verification-and-benchmarks.md) · [Evidence](docs/implementation/TEST-EVIDENCE.md)
- **Migrate:** [V1 to V2](docs/migration/v1-to-v2.md) · [V1 architecture baseline](docs/audit/V1-ARCHITECTURE-BASELINE.md)

## Contribute

Writ is open source because the governance of automated work should be inspectable, testable and open to challenge.

- Developers: build a package using the workshop, report friction and help improve contracts or integration coverage.
- AI practitioners and nontechnical users: describe where an automated workflow needs more control, better evidence or continuity.
- Researchers: scrutinize retrieval, decision correctness, acceptance and performance methodology.
- Security and infrastructure specialists: review trust assumptions, profile coverage and reproducibility; report security findings privately through the documented process.

Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [GitHub issues](https://github.com/infinri/Writ/issues). The project is distributed under the [MIT license](LICENSE).

**Built by Lucio Saldivar at [Infinri](https://infinri.com/about).** If the project is useful, consider starring it or [supporting its development](https://buymeacoffee.com/infinri).
