# Working on Writ

Check the current branch, working-tree changes and requested scope before editing. Use the contributor guide for V2 and V1 branch conventions, review requirements and documentation checks. The source map identifies the native runtime, separately built tools, historical harnesses and retained V1 inputs. [Contributing](CONTRIBUTING.md) · [Component map](docs/architecture/repository-layout.md)

For milestone work, match the task to a requirement or invariant. Read the relevant decision and recovery checkpoint, verify the recorded revision against the checkout and resume the authorized work. Update the handoff when a substantive milestone session ends with the observed implementation state, tests run, open gates and next task. [Session handoff](docs/implementation/SESSION-HANDOFF.md) · [Work state](docs/implementation/WORK-STATE.md) · [Tasks](docs/implementation/TASKS.md) · [Decision log](docs/implementation/DECISION-LOG.md)

Write tests first for changes to state transitions, policy precedence, approvals, canonicalization and contracts. Record the results actually observed and identify any qualification that still needs its designated environment or reviewer. Use disposable stores for integration tests. [Security invariants](docs/security/invariants.md) · [Test evidence](docs/implementation/TEST-EVIDENCE.md)
