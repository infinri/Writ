# M5a-12 qualification matrix implementation inventory

Each row below corresponds to one entry in the pinned
[manifest](../host-supervised/required-results.json) and the J-9
requirements in the verified source. Implementation status describes the
sandbox candidate. The manifest contains 22 positive/control pairs and four
standalone scenarios, for 48 distinct rows. Live qualification remains
pending for all rows. The saved candidate has 42 implementation-complete rows,
6 partial rows, 0 diagnostic-only rows and no missing rows. The fault service
runs four built-in control producers and can ingest both remaining control
records from reviewed independent producers. A signed record requires its
owner-plan key pin, exact child/parent bindings and successful case semantics.
The designated guest still needs the live producers below.

At checkpoint `4459a7ba3211ad8093adffd0f4250f37c85e68e6`, the manifest,
readiness validator, and inventory agreed on all row IDs. At that checkpoint, the ordinary
matrix emitted diagnostics for the four open positive rows, and the
fault service lacked producers for the open descriptor and job-denial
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
| P-FD-POSITIVE | Partial | The ordinary collector retains the released launcher instance, descriptor identities, real exit and teardown. Guest and host join the separately signed post-start status observation to the exact trial and measured child comparison. The specialist still supplies the post-start collector and independent wait/cleanup readbacks. |
| P-FD-CONTROL | Partial | The child imports a signed pair of independently measured inheritance and status trials. Admission rechecks invocation, artifact, pre-exec descriptor origin and the differing finished result. The specialist supplies the two approved fault operations and actual observations. |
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
| P-AGENT-DESKTOP-POSITIVE | Partial | Guest and stopped-disk readers bind the ordinary checks to signed physical-device and platform trials. They check session and process identity, write sequences, mapped and disappeared destinations, store access, registration and verification. The specialist supplies complete event-time write and native-provider instrumentation. The owner supplies the console, exclusive physical authenticator and native input. |
| P-AGENT-DESKTOP-CONTROL | Implementation complete | Require all eight detections against bound PAM sessions, exact human-polkit challenge, restored privileges and matching baseline measurements. Emit only after fixture cleanup succeeds. Live execution of the complete sequence remains required. |
| P-JOB-IDENTITY-POSITIVE | Implementation complete | Correlate the pinned release launcher's successful pre-gate identity check and verified helper with the exact workload and its live cgroup, credentials, descriptors, capabilities, AppArmor label and limits. Require clean termination. Live execution remains required. |
| P-JOB-IDENTITY-CONTROL | Implementation complete | The fault guest tests the skipped identity setup and gate EOF against exact job, launcher invocation, gate and workload evidence, then verifies ordinary launcher restoration. |
| P-JOB-DENY-POSITIVE | Partial | Guest and stopped-disk consumers join the ordinary release record to a separately signed ordinary subject and the authenticated comparison report, per-target observations and issuer pin. The specialist must produce the exact independent ordinary and comparison views. |
| P-JOB-DENY-CONTROL | Partial | The child imports the primary comparison and distinct signed measurement. The verifier checks the loose canary, changed child label, all seven locations, target identity and restoration. The specialist supplies the differential operations and independent per-trial readbacks. |
| P-LAUNCHER-ADMIT-POSITIVE | Partial | The private tracefs instance covers the ordinary refusal window, with CPU loss counters, launcher forks, subsequent executions, UID changes and job cgroup events. Guest and host require the storage inventory and a signed genuine overflow peer, same socket, release, journal, receiver map and window. The specialist must supply the genuine ordinary-endpoint overflow producer and qualify kernel trace coverage. |
| P-LAUNCHER-ADMIT-CONTROL | Implementation complete | The fault guest observes the same disposable agent receive peer refusal, protocol refusal under alternate admission configuration, and peer refusal after restoration. Each case binds the launcher invocation, watches jobs-root events and checks empty job inventories. |
| P-JOB-SERIAL-POSITIVE | Implementation complete | The ordinary jobs verify overlapping admission refusal, clean exit and teardown, first-job creation and successor absence of the same SysV and POSIX queue canaries and `/tmp` file. The observer checks exact IPC namespaces, pinned effective keyring denial and independent key-user absence before, between and after the jobs. Both jobs must obtain genuine `EPERM` from both required keyring syscalls under D-050. The separate planted-key residue control remains required. |
| P-JOB-SERIAL-CONTROL | Implementation complete | Require exact launcher log and protocol refusals for an attempt-local jobs entry, lingering job process and job-owned key. Require the ownership scanner to find each planted item at all seven host locations, including a POSIX message queue, and measure temporary pipe-form core policy and restoration. A missing location such as `/var/crash` is reported and prevents the row from passing. |
| LAUNCHER-PREREQUISITE-REFUSAL | Implementation complete | Observe exact refusal before hello with the required configuration unavailable and require ordinary success after restoration. |
| SUPERVISOR-CRASH | Implementation complete | Observe live workload and populated cgroup, terminate exact launcher instance, and require independent cleanup and successful subsequent launch. |
| BROKER-CRASH | Implementation complete | The exact-source guest build prepares protected release pins, scoped policy, static fact plan, registry, private attestation key, fresh-store manifest and separate original and successor admissions. All 44 readiness cases must pass before creating deployment proof and cutting over to the governed service. The authorized interruption, cleanup, durable uncertainty, restarted retry refusal and fresh successor remain to be measured live. |
| RUNTIME-PIN-REFUSAL | Implementation complete | Observe a successful ordinary launch, refusal for the actual digest mismatch, and ordinary success after restoration. |
