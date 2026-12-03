# Remaining qualification work and live experiments

The pinned [48-row inventory](MATRIX-INVENTORY.md) records implementation
status. The table tracks the open rows and affected completed companion cases. Unit tests
exercise evidence parsing, binding and refusal branches. Live trials must
produce the actual kernel, service and launcher observations.

| Row | Required result | Candidate and remaining implementation | Local verification and live experiment |
| --- | --- | --- | --- |
| P-NET-CONTROL | The comparison job reaches the exact inert TCP and abstract canaries that the ordinary job cannot reach. | The candidate fault service uses a separate launcher topology and verifies the pinned artifacts, exact namespace and inert listener observations. It also checks the ordinary launcher before and after. | The artifact verifier rejects substituted files. In a separate guest, run the reviewed fault-only unit and prove listener reachability in its view before the job, the job's nonce exchanges, and restoration. |
| P-PID-CONTROL | A comparison job sees the independent process canary when PID isolation is absent. | The ordinary test binds the actual service executable and PID. The fault service checks its started job against the inert live canary, read-only proc and ordinary restoration. | The ordinary test rejects a changed daemon PID. In the isolated control, require actual job start, canary PID visibility and clean termination. A setup failure supplies no comparison. |
| P-FD-POSITIVE | Only descriptors 0–2 remain after start. A post-start status-pipe comparison leaves the real exit and cleanup evidence unchanged. | The ordinary observer correlates the stable live process and cgroup with the exact release launcher, compares 0–2 against the workload report, and checks exit 37, kill proof and independent cleanup. The paired status-pipe check remains open. | Enumeration and exact-instance parsers have unit coverage. The disposable trial must bind the sample to the precise started launcher instance and observe real exit status and empty cgroup. |
| P-FD-CONTROL | Detect an inherited extra descriptor and the differing result of the reviewed status-processing fault build. | The separate artifact guard exists. Both integrated comparisons remain open. | Artifact substitution tests run locally. The fault guest must demonstrate both detections and preserve unrelated artifact and lifecycle isolation. |
| P-PEERCRED-CONTROL | The actual endpoint sees a genuinely unmapped peer as UID 65534 and refuses it. | The installed daemon runs a separate synthetic advisory endpoint in a receiving user namespace that excludes the measured agent UID. It requires EOF, an exact journal refusal for kernel UID 65534, ordinary before-and-after receipts, and independent cleanup. | Peer identity checks run locally. Live work must prove the kernel overflow mapping before interpreting the refused connection. |
| P-AGENT-DENY-POSITIVE | Measure all protected paths, core, logs, service endpoints, private mounts, process access and administrative policy as the configured agent. | The verdict combines the pinned agent report with the exact daemon journal invocation, independent live core policy and abstract socket inventory, synthetic core-storage and private-mount canaries, ptrace and noninteractive control checks. | Unit tests reject an owned abstract socket, pipe core policy and missing or accessible core canaries. The ordinary guest must measure the full row against the bound service and configured agent. |
| P-AGENT-DESKTOP-POSITIVE | Verify the complete live target inventory and actual agent denials or protocol authentication. | The signed offline Chromium installer, production authenticated read observer, exact cookie DB checks, and designated FIDO node comparison are in the candidate. The protected synthetic bootstrap uses production ledger ownership and verifier. Authenticated measurement requires a receipt for the same admitted guest boot, ledger, browser, configuration, and designated live device. The post-observation readback also rechecks both PAM sessions and process-start identities, the human seat and active VT, and ownership of the interactive display. The positive matrix predicate and full off-profile write observation remain open. | The networkless KVM guest needs a reviewed owner-only graphical console with guest-local input, same-boot enrollment and assignment of one disposable physical USB FIDO key. The operator completes the native PIN and touch prompts. The separate platform run needs a real offline platform provider and proof of human access and agent denial for its actual credential store. Follow the [desktop procedure](desktop-qualification.md). |
| P-AGENT-DESKTOP-CONTROL | Detect all eight comparisons and restore the baseline. | The wired verdict requires the path and address canaries, X11 grant and revocation, in-session polkit challenge, group and home controls, baseline reconciliation, and successful fixture cleanup. | Unit tests exercise the all-or-nothing verdict. Run all eight in the designated guest and retain the before/after session and socket evidence. |
| P-JOB-IDENTITY-POSITIVE | Observe the release gate identity and exact post-gate workload with required descriptors, capabilities, label, limits and cgroup. | The wired check binds the root peer and binary hashes, exact pre-gate journal entry, stable workload PID and live proc/cgroup evidence, then requires clean exit. | The tests reject another job’s gate evidence and an extra descriptor, and verify exact launcher pidfd binding and independent cleanup checks. Run once on the sealed ordinary image and retain its gate and workload record. |
| P-JOB-IDENTITY-CONTROL | Detect the skipped identity setup and the early gate release. | The fault service observes both exact job and launcher outcomes, then requires release restoration. | Artifact checks run offline. A fault-only guest must measure the expected refusal and early-release detection on distinct inert jobs. |
| P-JOB-DENY-POSITIVE | Measure the complete protected paths, endpoints, cgroups, process rights, namespaces and syscall denials in the job and reviewed comparison view. | The ordinary launcher now measures synthetic writes, protected directory opens, a POSIX queue, and the required syscall denials with exact termination and host residue readback. The ordinary job also measures bounded endpoint refusal, cgroup write-open attempts, and process-rights denials with independently bound namespace and target identities. The matrix retains the ordinary results as diagnostics. The authenticated comparison view and complete positive verdict remain open. | Check the ordinary artifact inventory offline. Run the ordinary and fault-only views in separate guests and retain per-target measurements. |
| P-JOB-DENY-CONTROL | Detect the loose canary, changed profile outcome and each controlled writable location in the separate comparison. | A standalone launcher-view /tmp experiment is present. The full comparison and independent per-location proof still need an integrated producer. | The artifact verifier runs offline. The fault-only guest must independently measure each canary and confirm cleanup. |
| P-LAUNCHER-ADMIT-POSITIVE | Refuse every required peer, request, source, deadline and unit configuration, with no job created. | The ordinary matrix records attempt-bound component checks for root EOF, 13 request refusals, configured-peer DAC, socket-unit failure and restoration, and drop-in absence. Requests require distinct launcher invocations, exact refusal reasons, pinned release digests where hello is present, empty before-and-after inventories and exact jobs-root events. The socket transition watch spans failure through restoration. | Synthetic evidence tests cover the component checks. The actual kernel-overflow peer must be measured at the ordinary launcher endpoint. Complete the live no-job proof over transient process, cgroup and storage state and require the positive matrix predicate before awarding the row. |
| P-LAUNCHER-ADMIT-CONTROL | Detect the altered admission policy using the real comparison endpoint. | The fault service checks peer refusal, acceptance to protocol followed by safe profile refusal, and restored peer refusal using the same synthetic agent identity. It requires exact invocation records and unchanged job state. | Verify distinct artifacts offline. In a fault-only guest, require direct observation of the changed admission outcome with an inert request. |
| P-JOB-SERIAL-POSITIVE | Refuse overlapping work, prove teardown and prove cross-job IPC, keyring and filesystem isolation. | Exact live overlap, post-job inventory and temporary filesystem isolation are in the candidate. The guest compares both IPC namespaces and the two queue lifecycles, records real syscall denials in each ordinary job, and independently checks job key-user absence before, between and after the jobs. | The static canary passed a local IPC namespace test. The absence probe fails in the creator's namespace and succeeds in a separate fresh namespace. In KVM require the first-job queue creation, verified distinct launcher IPC namespaces, successor ENOENT, the D-050 keyring measurements below and cleanup. |
| P-JOB-SERIAL-CONTROL | Detect the lingering process, keyring, jobs-root and per-location residue and unsafe core policy. | The wired check requires exact findings for a lingering job UID, its dummy key and named jobs-root entry, plus ownership canaries in all seven locations and core-policy restoration. A missing location refuses the row. | Serial observation tests run locally. Run and restore each control in the designated disposable guest. Verify libkeyutils and the actual `/dev/mqueue` mount before collecting the exact refusal or inventory evidence. |
| BROKER-CRASH | Verify durable start, exact process loss, cleanup, reconciliation, retry refusal and fresh successor through the production route. | The exact-source build prepares protected synthetic fixture documents, two scoped admissions, and the private attestation key. The policy includes the exact workflow protection, and the Rust snapshot fields accept the canonical J-7 content ID. The existing cutover still requires all 44 measured readiness cases. | Provision, deployment proof and fixture tests pass locally. A pinned Rust harness verified the generated contracts and ran broker provisioning against disposable SQLite using a test-only snapshot reader. The production deployment proof remains a live prerequisite. In the ordinary guest, preserve the bound proof, interruption journal, durable receipt transitions and successor result. The stopped-disk collector checks the exact attempt and source, the 44-case proof and its protected input digests, and the structured broker recovery summary before signing the full matrix. |

## Batched live sequence

Use the [reviewed build and owner procedure](BUILD.md) once the remaining
implementation exists. Prepare a single reviewed source SHA and signed package
snapshot. Use one ordinary disposable image for the unchanged launcher and
governed broker, and a separate disposable fault trial for comparisons.
Verify the two artifact sets before either trial, and retain their source and
artifact hashes. Run the desktop sequence while its two guest terminals and
real services are available. Run the broker interruption after every readiness
case passes. Preserve the stopped-disk evidence and confirm independent
absence for each attempt. Leave the protected host inactive while any
prerequisite remains open.

## Approved keyring criterion

[D-050](../../../docs/implementation/DECISION-LOG.md#d-050--qualify-ordinary-job-keyring-denial-owner-approved)
replaces the first-job successful key creation criterion. Require genuine
`EPERM` for `add_key` and `KEYCTL_JOIN_SESSION_KEYRING` in both ordinary
jobs, their effective pinned deny policy, and independent key-user absence
before, between and after them. Retain the separately planted-key residue
refusal in P-JOB-SERIAL-CONTROL and all existing queue, filesystem,
seriality, and cleanup checks. Guest execution is required to award either
serial row.

## Minimum separate trial evidence

The saved candidate registers separate network and PID comparison producers.
They require successful launcher-mediated measurements, independently
observed inert canaries, ordinary before-and-after evidence, exact artifact
and attempt identities, clean termination and cleanup. Use the reviewed
separate fault image for live measurements. The earlier direct proc probe
remains an observer baseline.

The descriptor controls still need exact-instance live comparison evidence.
Keep the already verified ordinary descriptor inventory and cleanup, and
require separately reviewed observations for the post-start status handling
difference and genuine extra descriptor through the fault launcher. The
identity control must separately establish each required fault outcome
against the matching gate journal and process lifecycle.

Once the case implementations are reviewed, follow the authenticated
[guest build](BUILD.md) and [fault evidence sequence](FAULT-EVIDENCE.md).
Preserve the signed plan, source and artifact digests, the measured /2 stopped-disk report,
child destruction receipt, ordinary 44-case readiness proof, full 48-row
result and ordinary destruction receipt before publication. Retain the
existing staging until backend scope, observer access and live evidence
have been reviewed. The [desktop procedure](desktop-qualification.md)
requires a console that presents the measured browser and a guest-exclusive
test authenticator in the same boot and attempt.
