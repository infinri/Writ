# M5a-12 commissioning decision, 26 November 2026

**Approved for implementation at zero additional spending.** The owner approved the host-supervised alternative and its changed trust assumptions on 26 November 2026. The binding amendment is recorded in the implementation decision log. Stage 1 is authorized for v2/architecture-rebuild with the verified publisher App ID. The containment gate remains open. Stage 2 awaits the reviewed promotion SHA and main trigger verification.

## Seats, entitlement and price

The second Team seat in the earlier proposal paid for a different human to approve changes to the private control branch. Team has no two-seat minimum. The Writ runbook requires owner approval of an exact revision; it does not prescribe a second licensed GitHub reviewer. Remove the second seat and the proposed mandatory second-person PR approval. Retain host-side approval of the exact source, controller revision, image and manifest for each attempt. A PR with zero required approvals supplies a change record only. If independent human review becomes a requirement, it needs a separately designated reviewer.

| Question | Finding |
| --- | --- |
| Which repositories can use an organization self-hosted runner group? | GitHub documents selected-repository access in the Free/Pro/Team version of its self-hosted runner guide. Selecting a single private control repository still makes other eligible workflows in that repository a scheduling concern. [Free/Pro/Team guide](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/manage-access) |
| Can a Team organization restrict that self-hosted group to one workflow path and ref? | GitHub documents this control for Enterprise Cloud and Server. In GitHub's own documentation source, the entire selected-workflows section is conditional on those two product versions. The Team guide documents repository selection and omits that section. The REST response schema is shared across editions. A runner name, job label or repository allowlist does not enforce the workflow restriction. [Versioned documentation source](https://github.com/github/docs/blob/main/content/actions/how-tos/manage-runners/self-hosted-runners/manage-access.md) · [Enterprise workflow policy](https://docs.github.com/en/enterprise-cloud@latest/actions/how-tos/manage-runners/self-hosted-runners/manage-access#changing-which-workflows-can-access-a-runner-group) |
| What would the original design cost? | Team lists USD 4 per seat/month. Even a single Enterprise seat at the listed USD 21 per user/month exceeds the previous USD 8/month budget. Actual Enterprise purchase terms may be higher. The Team-and-Enterprise announcement about GitHub-hosted macOS runners concerns a different runner product. [GitHub pricing](https://github.com/pricing) · [Hosted runner announcement](https://github.blog/changelog/2026-06-25-more-control-over-your-github-hosted-runners/) |

The authenticated account is the personal owner of public infinri/Writ. The prior membership query returned no organizations. The 26 November readback found both main and v2/architecture-rebuild unprotected and no effective rules on either. The architecture head has six ordinary check runs produced by GitHub Actions, App ID 15368.

## One alternative within budget

Use the existing KVM host as the sole scheduler. No GitHub runner is registered and no Actions job can claim a guest. The control software and owner-approval store live under separately protected host ownership, outside the checked-out Writ tree. A public PR, workflow, check result or webhook can identify a candidate for human review; none can authorize host execution. Only a local authenticated owner approval can enqueue an attempt. The owner binds the exact upstream repository, target ref, PR and tested SHA, source archive digest, control revision, guest image, required manifest, expiry and unique attempt. Admission rechecks GitHub's current PR/base/head facts and consumes the approval once. Revalidation before publication rejects stale or substituted commits.

The host stages immutable reviewed inputs and runs exactly one disposable Ubuntu 24.04 amd64 KVM guest per attempt, with a new overlay and private seed over a verified clean CI base. Use the existing hypervisor, a dedicated service identity, 2 vCPUs and 4 GiB as the starting allocation. Keep owner, publisher and hypervisor credentials outside the guest. For this alternative the guest has **no external network adapter**. Prestage dependencies, preserve the guest's internal isolated networking for workload tests and keep reference, builder and qualification disks separate. Verify local disk capacity before provisioning. The existing JIT request renderer, TAP profile, and private Actions workflow belong only to the original Enterprise design.

The immutable guest gate runs the full matrix under the existing privilege boundary. The host enforces the five-minute queue and 50-minute total deadlines independently, stops the guest, obtains bounded evidence through an isolated reader, validates all required outcomes against its own challenge and approved inputs, then destroys all per-attempt storage. Recovery and the independent watchdog must account for partial creation, cancellation and controller death. Every incomplete result fails closed. Only the dedicated host-side GitHub App may publish the containment context after authenticating the tested SHA and confirming resource absence. Restrict its installation to Writ, with metadata read and commit statuses write. Verify it has no administration, Actions-write or contents-write permission. Status permission is repository-wide, so restrict the publisher process to the one fixed context. Preserve the separate six Actions results.

**Approved contract amendments**

| Existing D-047/M5a-12 obligation | Proposed replacement and evidence |
| --- | --- |
| Private GitHub control repository, protected control workflow and ref, selected-workflow runner group and owner-authorized dispatch | Host-private, owner-reviewed control revision and per-attempt authorization. Prove a second workflow, a public fork, a webhook, a changed controller and a replayed approval cannot schedule a guest. Review the host identity, file ownership and approval-store access as part of commissioning. |
| Authenticate Actions run, attempt, job, restricted group, JIT assignment and terminal conclusion | Bind a durable host attempt ID and fresh challenge to the independently authenticated Writ PR/SHA and pinned driver. Record start, completion, deadline and cancellation in the private host ledger. Replace Actions terminal attestation with host-supervised matrix completion and verified guest evidence. GitHub no longer independently attests the containment job's execution. |
| Deregister JIT runner, revoke registration and verify absence | Demonstrate that the host never registers a runner, then verify absence of the guest process, overlay, seed and ephemeral capability on every exit. Retain serialized admission, external watchdog, bounded evidence, per-SHA fencing, App-bound publication, all required tests and separate VM acceptance. |

Incremental cost: **USD 0 in GitHub subscriptions, additional seats, hosted containment minutes and cloud compute**. This assumes the existing host has capacity and the existing public ordinary CI uses standard GitHub-hosted runners. Local electricity, storage use and operator time remain costs. No purchase, trial enrollment or paid upgrade is part of this proposal. [Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

## Exact Writ branch changes

Use a new additive repository branch ruleset named **Writ M5a verified changes**. Stage 1 targets exactly refs/heads/v2/architecture-rebuild. Stage 2 adds exactly refs/heads/main at V2 promotion after its check-producing paths are demonstrated. Until then main keeps its existing settings. No wildcard, exclusions, bypass actors, direct updates outside a PR, force pushes or deletions. Require the branch to be current with the target. Require zero additional GitHub PR approvals; the private owner approval remains mandatory to obtain the seventh result. Re-read live rules before installation and preserve any newly introduced requirements. The proposed change adds enforcement for the following seven contexts, with explicit producer IDs.

| Required context, exact spelling | Expected producer |
| --- | --- |
| V2 documentation and schemas | GitHub Actions, 15368 |
| Production Rust workspace (writ-kernel, writ-broker, writ-ledger-sqlite) | GitHub Actions, 15368 |
| M0 reference harness and audit drift | GitHub Actions, 15368 |
| M1 Rust prototype parity (functional, no benchmarks) | GitHub Actions, 15368 |
| M1 Go prototype parity (functional, no benchmarks) | GitHub Actions, 15368 |
| M1 property and differential tests (required; seeded CI profile) | GitHub Actions, 15368 |
| writ/isolated-containment | Dedicated publisher App ID obtained from GitHub after creation. An unset or wildcard source is invalid. |

The adjacent writ_ruleset.py renders the exact ruleset request body without sending it. Supply the verified **App ID**, distinct from its installation ID. The default renders stage 1. The promotion flag renders stage 2. Target ruleset creation at POST /repos/infinri/Writ/rulesets and update the same ruleset for promotion. Keep it unapplied until rehearsal succeeds. [GitHub ruleset API](https://docs.github.com/en/rest/repos/rules)

The ordinary workflow currently selects v2/** push and pull-request targets. Before including main, extend its triggers to the main promotion path and verify all six on the evaluated SHA. Requiring an approval only for commits already on the protected branch would deadlock pre-merge qualification. Amend the source-admission contract to authorize an explicitly reviewed same-repository PR candidate targeting the named branch and bind the current base and GitHub-evaluated test SHA. Invalidate on synchronize, base advancement or merge-SHA substitution. If GitHub evaluates a new SHA, require a fresh approval and evidence. Do not grant public PR code host execution through an Actions trigger.

## Commissioning evidence still required

1. Qualify the approved host authority, authenticated owner enrollment, complete matrix and independent observer before enabling the amended control path.
2. Build and verify the clean CI base, complete the immutable full matrix, and implement host admission, KVM lifecycle, bounded reader, watchdog, credential isolation and publisher. Test missing evidence, cancellation, timeout, replay, stale SHA, partial destruction and restart. Existing controller tests cover the old Actions-bound interface.
3. On an isolated rehearsal branch, demonstrate that each of the seven missing checks blocks merge, a wrong-App containment success fails, an old success cannot authorize a changed SHA, and direct updates cannot bypass the rules. Demonstrate the all-green case. Verify the App identity, the six canonical ordinary jobs and effective rules by readback.
4. Apply stage 1 only after the acceptance rehearsal, then repeat on the actual protected branch. Demonstrate main promotion separately before stage 2. Keep M5a-12 open until live matrix execution, cleanup, publication and merge enforcement all verify.

**Current implementation and owner registration instructions:** [Host-supervised qualification](../host-supervised/README.md).
