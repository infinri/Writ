# M5a-12 diagnostic guest build and remaining qualification

The guest service runs live pinned `writ-probe` reports under the service and
job identities. It binds the seed archive and the installed probe source
revision to the approved SHA. The result file contains observed rows only.
Direct job-UID measurements do not satisfy launcher-mediated acceptance.
The host rejects an incomplete matrix.

The [implementation inventory](MATRIX-INVENTORY.md) lists each pinned row and
its remaining requirements. All live rows await qualification.

| Acceptance rows | Implemented coverage |
| --- | --- |
| P-AGENT-USERNS, P-RENAME, P-FS-TYPE, P-ACL, P-HARDLINK, P-PEERCRED, P-AGENT-DENY, P-NO-SECRET | The reference collector supplies real agent and service observations, tmpfs and identity controls, protected log and canary fixtures, and restores modified guest state. The actual overflow peer control and remaining service exposure checks are listed in the implementation inventory. |
| P-CGROUP | The guest measures enabled controllers and effective limits in the actual launcher job and attempts write access under the job, service and agent identities. The same pinned service-side collector measures refusal in a separate unit without delegation. |
| P-OPENAT2 | A fresh bind mount with an independently identified target supplies the cross-device negative control to the pinned probe. Both rows await KVM validation. |
| P-USERNS | The positive uses the real launcher, compares all seven required namespace identities independently, and requires clean termination. The separate control uses a byte-identical copy of the private bubblewrap outside the AppArmor path grant and requires a reason-specific refusal. |
| P-PID, P-FD | P-PID now requires both the live process canary and a signal-permission and visibility check against the real `writ.service` main PID. It verifies the expected service executable and identity and tracks liveness with a pidfd. The build provisions the real daemon in unverified mode for this measurement. P-FD descriptor enumeration remains diagnostic until revision 6's post-start status-pipe check is covered. The pinned fault image has a PID comparison producer. The descriptor control remains open. |
| P-FS | The launcher compares hidden paths and writes through the ordinary profile, then requires the exact host canary to become readable through a separate pinned extra-bind profile. It verifies ordinary behavior again after restoration. |
| P-NET | The ordinary launcher checks a private loopback-only namespace and attempts connections to the production approval listener, a guest-local TEST-NET-1 listener and an abstract socket. The fault guest has a launcher-mediated control for the inert TCP and abstract endpoints, with ordinary behavior checked before and after. |
| P-KILL | The timeout scenario tracks detached and adopted descendants with pidfds, checks the launcher cgroup-kill result, and verifies process, cgroup and workspace cleanup. The separate process-group-only kill must leave an independently observed descendant alive in the exact launcher job. Both rows await KVM validation. |
| P-LIMITS | Bounded workloads measure memory OOM kills, denied forks and CPU throttling in the exact launcher job cgroup. The control removes only that dedicated job's PID cap, measures the kernel count above the capped limit, and verifies that all 16 workload children started without a denial event. Both rows await KVM validation. |
| P-JOB-IDENTITY, P-JOB-DENY, P-LAUNCHER-ADMIT | The fault guest wires the job-identity and launcher-admission controls. The admission verdict verifies refusal invocations, release pins, the complete jobs-root watch, an isolated loss-checked process/cgroup trace and the separately measured ordinary overflow peer. The job-denial verdict verifies ordinary and fault evidence against independently signed observations. Independent producers and live trials remain required. |
| P-JOB-SERIAL | The guest measures live connection serialization, post-job residue and `/tmp` isolation. The control requires exact residue refusals, all seven host-location ownership observations and restored core policy. Missing host locations stay missing. A source-built canary measures populated SysV and POSIX queues in the first job and absence in the successor, with independent IPC namespace observations. The ordinary jobs exercise the D-050 keyring syscall denials and the observer checks `/proc/key-users` before, between and after them. See [the row qualification record](ROW-QUALIFICATION.md#approved-keyring-criterion). |
| P-AGENT-DESKTOP | The guest diagnoses a real local graphical session, including agent and desktop credentials, terminals, active-seat inventory, process access, and TCP and Unix socket ownership and connection outcomes. The eight-control implementation awaits live qualification. The [desktop procedure](desktop-qualification.md) covers the signed offline browser and the remaining authenticated and device dependencies for the positive row. |
| RUNTIME-PIN-REFUSAL | Implemented using the real launcher. A successful no-op job, a specifically rejected digest mismatch, and success after restoration are required. This has yet to run in KVM. |
| LAUNCHER-PREREQUISITE-REFUSAL | Requires a successful no-op through the installed launcher, connection but no protocol hello with the required configuration absent, a matching journal diagnostic, and a successful no-op after restoration. Live validation is pending. |
| SUPERVISOR-CRASH | Runs a job through the installed launcher, observes its attempt-specific canary and populated cgroup, and signals the exact launcher main process. Requires the client to observe closure after start, independent cgroup and workspace absence, and successful successor admission. Product residue fails the check. Live validation is pending. |
| BROKER-CRASH | The broker is embedded in `writ-serviced` and the opt-in `runner.evaluate` route uses peer-bound sealing and ledger-backed execution. The installed qualification client can use that route. Fresh-store initialization and the live crash observer are implemented. The ordinary build stages the exact-source protected synthetic inputs. Governed initialization and cutover still require the deployment report from all 44 measured readiness cases. See [broker qualification requirements](BROKER-DEPENDENCY.md). |

Existing reference reports and historical qualification evidence remain separate.
This procedure builds a diagnostic candidate. The host rejects an incomplete matrix.

For the environment-dependent Rust regression gates, acquire the same signed
snapshot with the optional `--rust-regression` argument and run the
[offline regression procedure](../development/RUST-VALIDATION.md#disposable-guest-regression)
in a fresh networkless build guest before containment provisioning. Keep the
gate logs and exact source identity with the regression record.

## Desktop acceptance inventory

J-9 requires a point-in-time inventory against a real disposable desktop
session. Check the configured desktop and agent identities, login and seat
membership, actual process credentials and groups, and independent terminal
ownership. Measure access to each target and reconcile its identity across
collection. Missing, unverified, or changed targets leave the row open.

The disposable fixture opens separate PAM sessions on guest VTs, verifies
their logind identities and the active human seat, and checks that the
expected human process owns both X11 socket peers. It restores the
original VT and removes its own sessions and authority file. The guest
must expose the VT device and both fixture terminals. Live guest
verification and the remaining desktop targets are still required.

- Human home and live browser profiles, including read, list and write denial and confinement of approval state to the profile.
- Xauthority and Xhost grants, X11 filesystem and abstract sockets, Xwayland and Wayland display authorization.
- The runtime directory, session bus, portals, PipeWire and PulseAudio endpoints.
- Desktop and kernel keyrings, SSH and GPG agents, protected FIDO device nodes and platform passkey state.
- Polkit authorization and challenge behavior, logind and active-seat separation, terminal separation and disabled legacy TIOCSTI.
- Human processes, including trace, signal and environment denial, restricted ptrace policy and the documented command-line visibility residual.
- All desktop-owned TCP listeners and addressed Unix sockets, including abstract sockets, with target ownership and a measured connection denial or protocol-specific authorization refusal.

Run all eight controls in the disposable guest. The current diagnostic covers
readable decoy, group-readable dummy home canary, extra agent supplementary
group, and reachable desktop-UID filesystem, loopback TCP and abstract Unix
socket canaries. Each of the three sockets serves a fresh nonce to the agent
identity and closes after one connection. The X11 control creates a dedicated
local-only Xvfb display, verifies its socket peer, then measures denial, the
local-user grant, and denial after revocation. The polkit check asks about the
exact desktop session leader and agent process without opening an interactive
prompt. Acquire their signed packages with `--desktop-controls`. All controls
and remaining target measurements require live guest verification before either
desktop row can be awarded.

## Owner sequence for live use

Hold these operations until the remaining matrix code is ready or a targeted
KVM result is needed to resolve a specific implementation question. There is
no additional staging rehearsal required now.

1. Preserve the existing R3 staging and historical guests. Extract and verify
   the candidate in a fresh directory. Keep host services inactive and the
   publisher key unprovisioned. Run the existing suites and the guest suite.

   ```sh
   cd /absolute/path/to/extracted-candidate
   bundle_root=$PWD
   sha256sum -c SHA256SUMS
   python3 -B -m unittest discover -s host-supervised
   python3 -B -m unittest discover -s provisioning
   PYTHONPATH="$bundle_root/host-supervised" python3 -B -m unittest discover -s guest
   ```

2. In the owner-trusted Writ checkout, supply the independently reviewed
   source commit, a same-repository push remote, and a fresh branch name.
   The script verifies the live target SHA and requires the reviewed source
   tree to differ from it. It creates a marker commit with that exact tree,
   pushes the new branch and opens a draft PR. It has no merge operation.

   ```sh
   cd /absolute/path/to/trusted-Writ-checkout
   bash "$bundle_root/install/create-rehearsal-pr.sh" REVIEWED_COMMIT origin m5a12/rehearsal-01
   ```

   When the owner has reviewed the resulting PR and it is ready for rehearsal,
   mark it ready on GitHub. Fetch GitHub's current merge ref and verify its SHA
   and parents against the PR. Recheck after any base or head change.

   ```sh
   pr=REPLACE_WITH_REHEARSAL_PR_NUMBER
   gh pr ready "$pr" --repo infinri/Writ
   gh api "repos/infinri/Writ/pulls/$pr" --jq '[.merge_commit_sha,.base.sha,.head.sha] | @tsv'
   git fetch https://github.com/infinri/Writ.git "refs/pull/$pr/merge"
   git rev-list --parents -n 1 FETCH_HEAD
   ```

3. On Ubuntu 24.04 amd64, use the Canonical-verified pristine qcow2 and an
   independently verified Ubuntu archive keyring. Choose a fixed UTC Ubuntu
   snapshot timestamp, with seconds and a trailing Z. This script extracts
   the base image's dpkg status read-only, solves the dependency closure
   relative to those base packages, and downloads the missing or upgraded
   packages. It records exact versions, signed release files, apt indices,
   solver output and SHA-256 checksums. Historical release freshness is
   evaluated against the selected snapshot. Signature and package digest
   checks remain required. Record the printed authenticated snapshot manifest
   digest in the reviewed build input record. Supply that value independently
   to the build guest.

   ```sh
   bash "$bundle_root/guest/acquire-ubuntu-snapshot.sh" \
     YYYYMMDDTHHMMSSZ /absolute/path/to/verified-base.qcow2 VERIFIED_BASE_SHA256 \
     /usr/share/keyrings/ubuntu-archive-keyring.gpg VERIFIED_KEYRING_SHA256 \
     "$HOME/m5a12-ubuntu-snapshot" --rust-regression --desktop-controls
   ```

4. Build the probe and launcher binaries in a trusted detached checkout of
   the recorded synthetic merge SHA. Use the repository-pinned Rust 1.99.1
   distribution and the checksummed vendored Cargo dependencies. Assemble
   a new private build-input directory.

   ```sh
   set -eu
   tested_sha=REPLACE_WITH_VERIFIED_SYNTHETIC_MERGE_SHA
   git worktree add --detach "$HOME/m5a12-tested-source" "$tested_sha"
   cd "$HOME/m5a12-tested-source"
   test "$(git rev-parse HEAD)" = "$tested_sha"
   rustc +1.99.1 --version
   cargo +1.99.1 build --offline --locked --release -p writ-hostsys --bin writ-probe
   cargo +1.99.1 build --offline --locked --profile launcher -p writ-containment
   cargo +1.99.1 build --offline --locked --release -p writ-service --bin writ-serviced
   umask 077
   inputs=$(mktemp -d "$HOME/m5a12-build-inputs.XXXXXX")
   git archive --format=tar --output="$inputs/source.tar" "$tested_sha"
   cp Cargo.lock target/release/writ-probe target/launcher/writ-job-launcher target/launcher/writ-cgroup-exec target/release/writ-serviced "$inputs/"
   (cd "$inputs" && sha256sum Cargo.lock source.tar writ-probe writ-job-launcher writ-cgroup-exec writ-serviced > BUILD-INPUTS.sha256)
   printf 'Build inputs: %s\n' "$inputs"
   ```

5. Start a fresh, networkless disposable **build** guest from the verified
   base with its own overlay. Follow the trusted checkout's
   `m5/reference-vm/PROVISIONING.md` for the KVM and overlay setup. Use the
   owner console and read-only build media, with no host filesystem or
   credential passthrough. Inside the build guest, create the designation
   and run the image construction script. It checks the original package
   inventory, replays pinned packages offline, provisions the reference
   launcher and the production daemon, and installs the qualification service.

   ```sh
   set -eu
   test ! -e /etc/writ-disposable-vm
   printf '%s\n' writ-disposable-vm/1 name=writ-m5a12-qualification > /etc/writ-disposable-vm
   chmod 0644 /etc/writ-disposable-vm
   bash /mnt/build/bundle/guest/build-in-guest.sh /mnt/build/snapshot /mnt/build/inputs \
     VERIFIED_BASE_SHA256 VERIFIED_SYNTHETIC_MERGE_SHA REVIEWED_SNAPSHOT_MANIFEST_SHA256
   systemctl poweroff
   ```

6. On the laptop, independently confirm that only the disposable build VM
   has stopped. Seal its overlay to a new standalone image and record the
   checksum. Keep the original overlay, release metadata and package
   inventory. The rebuild is recipe- and input-pinned. The qcow2 bytes can
   vary between runs.

   ```sh
   bash "$bundle_root/guest/seal-image.sh" /absolute/path/to/stopped-build-overlay.qcow2 \
     "$HOME/m5a12-diagnostic-image"
   ```

Stop at diagnostic image staging. Live acceptance still requires the complete
matrix, verified destruction, authenticated status readback and merge blocking.
Run the ordinary and fault-control reference trials on separate disposable
guests made from the reviewed source and pinned inputs. The
[reference trial procedure](../../reference-vm/README.md) gives the build and
guest commands for the ordinary and fault-only binaries. Preserve the raw
reports, exit states and measured controls with the tested SHA. Require each
expected refusal and successful restoration of the ordinary profile. The
current reference wrapper still needs integration with the real service
endpoints. The protected [fault evidence procedure](FAULT-EVIDENCE.md) binds the parent
and child using a separate owner signature, reads the stopped child through
the isolated disk reader, and verifies the independent observer's receipt before
the ordinary image receives the exact report on its read-only seed. The
ordinary stopped-disk claims are compared with the report before signing.
The protected child launch and recovery code selects the separate fault guest
service. The service dispatches four of the six assigned control IDs.
The controller, authorized package verification, publisher and ordinary
seed consumer require the measured `writ-m5a12-fault-report/2` contract.
The full fault roster and live measurements remain open.
The unchanged 44-case gate still precedes governed cutover and the 48-row
manifest still controls publication.

Once the guest implementation and prerequisite trials are ready, use the
[protected host procedure](../M5a-12-install-review.md) for installation,
admission, live execution, independent destruction, publication and the four
merge-blocking rehearsals. Preserve the source archive checksum, snapshot
signature and package inventory, sealed image checksum, full regression logs,
signed admission, controller result, observer receipt and GitHub readbacks.
