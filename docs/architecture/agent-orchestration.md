# Optional agent orchestration, evidence and evaluation

This is the design for a future managed package loop. The current package runner executes a declared retrieval workflow without calling a model. The M5 model workspace separately exercises bounded provider interactions. [Package tutorial](../../m11/README.md) · [Model contracts](../../m5/model-contracts/README.md)

An external host owns its agent loop. A future Writ-managed runner would consume model events, propose actions to the broker and record task artifacts. Both designs use typed task and evidence contracts. A model proposal carries no authority to execute.

## Task lifecycle

1. Intake authenticated actor, pack, goal, input schema, privacy requirements and limits.
2. Plan scoped workflow with evidence requirements and human gates.
3. Retrieve/observe sources and record provenance; treat external content as untrusted.
4. Produce typed artifacts, not just chat text.
5. Validate through registered evaluators; explicitly identify unknowns and contradictions.
6. Require authenticated human approval for governed effects or designated high-stakes final signoff.
7. Persist legitimate observations and approved memories; never auto-promote an agent claim to policy.
8. Return final artifacts, evaluation details, incomplete criteria and receipts.


```mermaid
flowchart TD
    A["Understand task and requirements"] --> B["Plan and set evidence requirements"]
    B --> C["Retrieve evidence and produce artifacts"]
    C --> D{"Independent checks satisfied?"}
    D -->|"Unknown or incomplete"| E["Identify gaps and request review"]
    E --> B
    D -->|"Yes"| F{"Human signoff required?"}
    F -->|"Yes"| G["Ask authorized human"]
    G -->|"Not granted"| E
    G -->|"Granted"| H["Return artifacts and receipts"]
    F -->|"No"| H
```

This is the proposed managed workflow. The current declarative runner does not perform this model loop.

## Evaluation taxonomy

| Type | Examples | Authority |
|---|---|---|
| Mechanical | Schema, test, deterministic static validator | Can prove its stated narrow property |
| Evidence-based | Citation resolution, source consistency, independent corroboration | Limited to available sources |
| Model-assisted | Review hypothesis, synthesis, usefulness | Advisory, not independently verified |
| Human | Expert approval, high-stakes interpretation | Trust derives from authenticated reviewer and defined scope |

Every validator has a versioned rubric and declared failure mode. An unavailable verification step yields incomplete/needs_review rather than automatically passing.

## Budget and safety

Per-task limits include model calls, total tokens, cost, tool calls, graph expansion, wall time and retries. Cancellation stops work not yet executed; it cannot undo an irreversible external effect. Evidence is tenant scoped. Provider fallback must respect residency and privacy. No mandatory multi-agent swarm or remote workflow engine for local tasks.

See [Model Runtime](model-agnostic-runtime.md), [Capability Packs](capability-packs.md), [security invariants](../security/invariants.md).
