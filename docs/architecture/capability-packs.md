# Domain-independent Capability Packs

A package manifest declares task types, workflows, artifact schemas and capability requirements. The scoped registry verifies the signed envelope, installs an immutable version and records its enabled state. The executable profile accepts ordered `knowledge.search` and `record` steps, one JSON artifact, ephemeral memory and empty evaluators. Effectful tools and human-gated workflows are outside this profile. [Custom package tutorial](../../m11/README.md) · [Registry execution](../../m6/management/src/pack_registry/execution.rs)

## Manifest design

The signed envelope binds the tenant and project, publisher key, package ID and version, artifact contracts and rubric references. The registry currently accepts the exact compatibility value `2.0`. An installed manifest can declare more than the runner supports. For execution, the selected workflow must have exactly the two supported steps and no human gates. Its manifest must declare one artifact and empty tool and evaluator lists. The registry checks that the selected version is active before starting a new run. [Envelope and workflow checks](../../m6/management/src/packs.rs) · [Run and readback](../../m6/management/src/pack_registry/execution.rs)

<a id="m0-demonstration-scenarios"></a>

## Domain design examples

The first three domains have unsigned M0 fixtures that exercise the proposed package schema. Business operations is a proposed use case. [Fixture inventory](../packs/README.md) · [Capability Pack schema](../contracts/capability-pack.schema.json)

| Pack | Example tasks | Artifacts | Evidence |
|---|---|---|---|
| Software Engineering | Code investigation, PR review, implementation validation | Findings, patch, tests, change plan | Diff/line references, test evidence |
| Research & Investigation | Source discovery, verification, counterevidence, synthesis | Cited report, claim ledger | Dated sources, claim provenance, uncertainty |
| Review & Audit | Document review, rubric assessment, compliance issue spotting | Findings, disposition, rubric result | Exact document locations, verification and human signoff |
| Business Operations | Data intake, reconciliation, approvals, workflows | Operational records, receipts | Source systems, authorization and quality checks |

Research and Review are **not restricted to repositories or coding**. Higher-risk domain packs require domain-specific safeguards and qualified human review.

## Proposed workflow and evaluation interfaces

~~~text
PackRegistry.resolve(pack_id, version, scope) -> VerifiedPack
TaskPlanner.instantiate(pack, task_input, actor) -> TaskSpec
AgentRunner.execute(task, model_or_host, budget) -> TaskEvents
Evaluator.verify(artifact, rubric, evidence) -> EvaluationRecord
MemoryPort.record(verified_observation, consent_and_scope) -> MemoryReceipt
~~~

An evaluator distinguishes: deterministic checks, source-backed evidence, model-assisted hypotheses and authenticated human signoff. A model labeling a finding "verified" does not make it independently verified. Unknown or contradictory evidence must be surfaced, not silently incorporated into durable Recall as fact.

Packs may compose, but must declare dependency/version and artifact conflicts; security policy is not last-writer-wins. A pack cannot substitute a workflow phase for an approval grant.

## Security and release criteria

The registry verifies publisher trust and dependency bindings. The runner refuses unsupported workflows before reading evidence. Effectful capabilities require separate broker authorization. Future profiles that write Recall or evaluate citations need tests for consent, scope, conflicting sources and fabricated evidence.

Executable WASM packs and distributed orchestrators are deferred until the capability/broker contracts are stable.
