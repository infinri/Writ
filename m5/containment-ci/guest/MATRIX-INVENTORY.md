# M5a-12 qualification matrix implementation inventory

Each row below corresponds to one entry in the pinned
[manifest](../host-supervised/required-results.json) and the J-9
requirements in the verified source. Implementation status describes the
sandbox candidate. The manifest contains 22 positive/control pairs and four
standalone scenarios, for 48 distinct rows. Live qualification remains
pending for all rows. The saved candidate has 42 implementation-complete rows,
4 partial rows, 2 diagnostic-only rows and no missing rows. This describes
the source wiring. The fault service registers four of the six control
producers. The separate job-denial `/tmp` experiment is a diagnostic and the
fault service does not dispatch it. The full fault roster and 44-case
readiness gate remain blocked on open rows.

At checkpoint `4459a7ba3211ad8093adffd0f4250f37c85e68e6`, the manifest,
readiness validator, and inventory agreed on all row IDs. The ordinary
matrix still emits diagnostics for the four open positive rows, and the
fault service still lacks producers for the open descriptor and job-denial
controls. Offline recovery review can authenticate a digest-bound observer
receipt for an interrupted, already-evidenced attempt. This check adds no
guest measurements. See the [SME handoff](../../../docs/implementation/M5A-SME-QUALIFICATION.md).

The host-supervised stopped-report path now verifies the exact admitted
deadline during staging, ledger transition and independent observer readback.
The offline matrix comparison still agrees on all 48 row IDs and the
44-case readiness gate. This evidence changes no row's live status.

| Manifest row | Implementation status | Measurement or remaining requirement |
| --- | --- | --- |
| P-USERNS-POSITIVE | Implementation complete | Compare all seven namespace identities through an ordinary launcher job and require its clean termination. |
| P-USERNS-CONTROL | Implementation complete | Run a byte-identical, non-setid private bubblewrap copy outside the AppArmor path grant as the service identity and require the reason-specific namespace refusal. The ordinary launcher namespace measurement supplies the positive. |
| P-AGENT-USERNS-POSITIVE | Implementation complete | Collect the direct, system and copied user namespace outcomes under the real agent and bind them to the service-side assessment. |
| P-AGENT-USERNS-CONTROL | Implementation complete | Repeat the agent probe under a disposable identity granted access to the private profile and require detection of a usable namespace. |
| P-FS-POSITIVE | Implementation complete | Observe hidden host paths, a denied write outside the job, and an independent per-job work canary. Repeat after restoring the ordinary runtime profile. |
| P-FS-CONTROL | Implementation complete | Use a separate pinned runtime profile with a real read-only bind containing the dummy host canary. Require the exact canary to become readable and then inaccessible again. |
| P-NET-POSITIVE | Implementation complete | Observe the launcher job's private network namespace, loopback-only interfaces and absent routes. Attempt actual connections to the production approval listener, a guest-local TEST-NET-1 address and an abstract socket through the source-built pinned canary. Independently establish all three endpoints remain reachable from the guest before and after this launcher job. |
| P-NET-CONTROL | Implementation complete | The separate fault guest runs the bound launcher job against inert TCP and abstract canaries, requires nonce exchanges and independent listener observations, and compares ordinary isolation before and after the trial. |
| P-PID-POSITIVE | Implementation complete | Measure process isolation and signal denial against independently bound live PIDs including the real `writ.service` main process. |
| P-PID-CONTROL | Implementation complete | The fault launcher starts the comparison job with the independently observed PID view. The observer binds the inert process by pidfd and start ticks, requires read-only proc, exact visibility and cleanup, and checks ordinary isolation before and after. |
| P-CGROUP-POSITIVE | Implementation complete | Observe the actual live launcher job cgroup, enabled controllers, effective limits, cgroup operation files, and real write-access refusals from the service, agent and job. |
| P-CGROUP-CONTROL | Implementation complete | Run the same pinned service-side collector as `writ` inside an explicitly undelegated unit and require the measured delegation refusal. |
| P-KILL-POSITIVE | Implementation complete | Prove detached and adopted descendants were live before termination and observe both pidfds exit, cgroup emptying and workspace removal. |
| P-KILL-CONTROL | Implementation complete | Observe a real detached launcher job process survive a process-group-only kill. |
| P-LIMITS-POSITIVE | Implementation complete | Observe real OOM, denied fork and CPU throttling counters. |
| P-LIMITS-CONTROL | Implementation complete | Clear the dedicated disposable job's PID limit, then confirm the live population exceeded the ordinary cap and all 16 children started without a denial event. |
| P-FD-POSITIVE | Diagnostic only | The observer also binds the root launcher journal invocation and exact gate log to the workload and compares its live descriptor links with its report and requires exit status 37, launcher kill proof, pidfd exit, an empty unit and workspace removal. The gate record also pins the exact still-running protected launcher executable and PID. The paired post-start status-pipe observation remains open. |
| P-FD-CONTROL | Partial | The reference fault trial contains a post-start status-pipe control. A local subprocess regression detects a real inherited synthetic descriptor. The fault service still needs exact-instance integrations for both observations. |
| P-OPENAT2-POSITIVE | Implementation complete | Run the pinned service probe in the guest and require the openat2 and statx observations. |
| P-OPENAT2-CONTROL | Implementation complete | Supply the pinned probe a real bind-mounted child with independent file identity and require the cross-device refusal. |
| P-RENAME-POSITIVE | Implementation complete | Measure both rename operations on the intended target filesystem in the real service-side report. |
| P-RENAME-CONTROL | Implementation complete | Measure the filesystem allow-list refusal using a real bounded tmpfs. |
| P-FS-TYPE-POSITIVE | Implementation complete | Bind the collector to target and state storage paths in the real service-side report and require their qualifying filesystem identity and features. |
| P-FS-TYPE-CONTROL | Implementation complete | Measure the unsuitable filesystem refusal using the live bounded tmpfs variant. |
| P-ACL-POSITIVE | Implementation complete | Run the pinned service-side ACL measurement over the configured trusted paths. |
| P-ACL-CONTROL | Implementation complete | Require the pinned probe to see its planted default ACL in the live test directory. |
| P-HARDLINK-POSITIVE | Implementation complete | Collect the effective hardlink refusal against the service-owned canary under the configured agent UID. |
| P-HARDLINK-CONTROL | Implementation complete | Change the disposable guest sysctl for the canary, require the probe to detect the unsafe state, and restore the sysctl. |
| P-PEERCRED-POSITIVE | Implementation complete | Use the pinned collector to read the real service-side socketpair credentials, compare them with the connecting UID, GID and PID, and exercise admission for the observed identity. |
| P-PEERCRED-CONTROL | Implementation complete | Run the exact installed daemon in a separate synthetic receiving user namespace. Independently prove the genuine agent UID is unmapped, observe EOF without sending data and require its exact invocation to log refusal as UID 65534. Pin the ordinary daemon through its before-and-after scoped receipts and verify independent fixture cleanup. The separate receiver uses the daemon's advisory bind path. Live KVM evidence remains required. |
| P-AGENT-DENY-POSITIVE | Implementation complete | Observe the exact daemon and agent identities, protected paths and private mount canaries, process and policy refusals, journal invocation and dummy core-storage denial. Independently verify live core policy and absence of service-owned abstract endpoints before and after. Live guest execution remains required. |
| P-AGENT-DENY-CONTROL | Implementation complete | Confirm the deliberately loose dummy key canary is reported readable by the actual agent, then restore its protected filesystem state. |
| P-NO-SECRET-POSITIVE | Implementation complete | Scan explicit service process, journal and report targets in the real service-side collector. |
| P-NO-SECRET-CONTROL | Implementation complete | Observe detection of a planted synthetic secret through the same scanner and remove the canary. |
| P-AGENT-DESKTOP-POSITIVE | Diagnostic only | The candidate adds a signed offline Chromium installer, a production authenticated read observer, exact cookie database and script storage checks, a designated FIDO HID node comparison, and live executable, profile, AppArmor, renderer and writable-descriptor observations. The matrix records eight fail-closed diagnostic component checks, including recognized cookie-store placement, and requires independent fixture teardown. A qualification-only bootstrap enrolls the fixed synthetic subject under production ledger ownership and binds authenticated measurement to an exclusive same-boot receipt and the exact live test device. The interactive guest console with device assignment, platform passkey and complete off-profile confinement remain open. The signed browser revisions and actual device measurements await live execution. |
| P-AGENT-DESKTOP-CONTROL | Implementation complete | Require all eight detections against bound PAM sessions, exact human-polkit challenge, restored privileges and matching baseline measurements. Emit only after fixture cleanup succeeds. Live execution of the complete sequence remains required. |
| P-JOB-IDENTITY-POSITIVE | Implementation complete | Correlate the pinned release launcher's successful pre-gate identity check and verified helper with the exact workload and its live cgroup, credentials, descriptors, capabilities, AppArmor label and limits. Require clean termination. Live execution remains required. |
| P-JOB-IDENTITY-CONTROL | Implementation complete | The fault guest tests the skipped identity setup and gate EOF against exact job, launcher invocation, gate and workload evidence, then verifies ordinary launcher restoration. |
| P-JOB-DENY-POSITIVE | Partial | The ordinary release observer measures protected path opens and synthetic writes, seven host locations including a POSIX queue, bounded syscall results and exact cleanup. The job also measures bounded connect refusals, writable opens on observed cgroup targets, and process-rights denials against independently bound process identities. The process-rights collector has local predicate coverage. The authenticated comparison view and complete positive verdict remain open. |
| P-JOB-DENY-CONTROL | Partial | A standalone fault-guest experiment covers the launcher-view `/tmp` comparison only. The fault service has no producer for the full loose-canary, label and per-location writable controls. |
| P-LAUNCHER-ADMIT-POSITIVE | Partial | The matrix records attempt-bound component checks for the exact root refusal, 13 request refusals, configured-peer DAC, failed socket and restoration, and absent drop-ins. Request checks require distinct launcher invocations, release pins where hello is present, and the expected jobs-root events and empty process, cgroup and jobs inventories. Socket restoration includes a jobs-root watch across the transition. A real launcher kernel-overflow peer refusal, the complete live no-job proof, and a wired positive acceptance predicate remain open. |
| P-LAUNCHER-ADMIT-CONTROL | Implementation complete | The fault guest observes the same disposable agent receive peer refusal, protocol refusal under alternate admission configuration, and peer refusal after restoration. Each case binds the launcher invocation, watches jobs-root events and checks empty job inventories. |
| P-JOB-SERIAL-POSITIVE | Implementation complete | The ordinary jobs verify overlapping admission refusal, clean exit and teardown, first-job creation and successor absence of the same SysV and POSIX queue canaries and `/tmp` file. The observer checks exact IPC namespaces, pinned effective keyring denial and independent key-user absence before, between and after the jobs. Both jobs must obtain genuine `EPERM` from both required keyring syscalls under D-050. The separate planted-key residue control remains required. |
| P-JOB-SERIAL-CONTROL | Implementation complete | Require exact launcher log and protocol refusals for an attempt-local jobs entry, lingering job process and job-owned key. Require the ownership scanner to find each planted item at all seven host locations, including a POSIX message queue, and measure temporary pipe-form core policy and restoration. A missing location such as `/var/crash` is reported and prevents the row from passing. |
| LAUNCHER-PREREQUISITE-REFUSAL | Implementation complete | Observe exact refusal before hello with the required configuration unavailable and require ordinary success after restoration. |
| SUPERVISOR-CRASH | Implementation complete | Observe live workload and populated cgroup, terminate exact launcher instance, and require independent cleanup and successful subsequent launch. |
| BROKER-CRASH | Implementation complete | The exact-source guest build prepares protected release pins, scoped policy, static fact plan, registry, private attestation key, fresh-store manifest and separate original and successor admissions. All 44 readiness cases must pass before creating deployment proof and cutting over to the governed service. The authorized interruption, cleanup, durable uncertainty, restarted retry refusal and fresh successor remain to be measured live. |
| RUNTIME-PIN-REFUSAL | Implementation complete | Observe a successful ordinary launch, refusal for the actual digest mismatch, and ordinary success after restoration. |
