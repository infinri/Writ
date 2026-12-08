# Writ V2 security policy and trust model

> **Specification, not certification.** No implementation of the V2 security model has yet been released from this branch.

The most important distinction: **host hooks can refuse selected host tool calls, but do not automatically sandbox a process or control every side effect.** Writ may claim prevention only where it owns or reliably mediates the execution path.

## Trusted base

The trusted base comprises the kernel, policy evaluator, capability broker, durable approval/receipt store, host's authenticated identity binding and any configured host sandbox. Model output, prompts, transcripts, retrieved documents, shell strings and graph content are untrusted input.

## Protected capabilities

Policy evaluation applies to normalized actions (for example file.write, process.execute, network.egress, repository.publish, authority.promote) regardless of the host-specific tool that originated the request. Unsupported host operations must be explicitly disclosed; do not claim all Bash or external-process operations are mediated by a hook.

## Failures

Policy or broker uncertainty on privileged operations defaults to **deny/error**, not silent allow. Advisory context retrieval may degrade to empty/abstain without blocking work. A local personal-use mode may permit clearly labeled ungoverned fallback only if it is outside enterprise enforcement claims, enabled by a trusted operator and auditable.

## Approvals

A human approval is bound to principal, tenant, action, canonical target, content/action digest, policy version, expiry and nonce. It is durable and consumed atomically. A transcript line or an LLM claim cannot mint, expand or renew one.

## Reporting

Use the repository's private reporting channel when enabled, or the security contact designated for the installation. Include the affected version, profile, platform, package or component identity, observed impact and a way to contact the reporter. Keep credentials and customer records out of reports. [Private vulnerability report](https://github.com/infinri/Writ/security/advisories/new)

The release owner records the report, assigns a triage owner and traces affected versions to their source, lockfile, built components and installation SBOM. Record exposure and available containment for each affected profile, including any release gate that applies to a locked dependency. Review the patch, its dependency and licence changes, and the exact-source CI results. Exercise the prior, patched and rolled-back installation against the same acceptance evidence. For a stateful service, verify the pre-change recovery point, schema compatibility, audit continuity and outstanding effects before approving cutover or rollback. Retain the patch digests, test outcomes, approvals and operator observations with the release. Notify affected operators through their agreed incident channel and update the advisory with the affected and fixed versions. [Native package verification and rollback](m12/migration-fixtures/README.md) · [Incident and recovery procedure](docs/operations/incident-and-recovery.md)

The local and enterprise installation archives include this reporting policy. On a signed read-back stage, the release workflow applies the repository's credential rule SEC-CRYPTO-KEY-001 to the manifest-bound operator and schema sources. The report identifies files, digests, rules and line numbers. Binary, upstream dependency, deployment-secret and repository-history scanning have separate coverage.

## Model- and domain-pack threats

A ModelAdapter is an untrusted suggestion source, not a permission authority. Capability Packs declare symbolic tool requirements, never permissions. Research citations and review scores are evidence whose authenticity is separately validated. Cross-provider fallback must respect the tenant's data-residency and approved egress restrictions. See [model runtime](docs/architecture/model-agnostic-runtime.md) and [packs](docs/architecture/capability-packs.md).
