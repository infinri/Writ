# M5a independent security qualification handoff

**Review baseline:** verified owner provenance `f3e17050858ceab69ac50559e536abec00b3c5d1`, plus the reviewed candidate overlay. Before a live run, the owner records the exact candidate source and archive digests, control revision, sealed ordinary and fault image digests, and installed artifact hashes. The provenance base alone does not identify the candidate.

The [pinned inventory](../../m5/containment-ci/guest/MATRIX-INVENTORY.md) records 42 implementation-complete rows and six partial rows. All 48 await live qualification. M5a-07a remains partial, M5a-12 remains open, and M5b remains unaccepted.

## Scope and authority

- D-047 keeps containment CI on an owner-hosted, disposable guest. The sandbox is for candidate development and synthetic validation. The owner controls admission and activation. The protected controller consumes the durable single-use claim and signs the stopped-disk result. The independent observer checks host lifecycle state with its own authority and signs the destruction receipt. The publisher verifies the bound package under its separate identity. See the [approved decisions](DECISION-LOG.md) and [installation review](../../m5/containment-ci/M5a-12-install-review.md).
- D-049 limits governed execution to trusted service-to-launcher composition and `runner.evaluate` through the existing peer-bound socket. Specialist review should cover ledger-derived authorization, durable runner start, exact-request fencing and non-redispatch. Governed cutover requires the existing 44 measured readiness cases. M5a-07a acceptance also needs the measured broker interruption, cleanup, durable uncertainty, retry refusal and fresh successor.
- D-050 requires genuine `EPERM` for both required ordinary keyring syscalls, independent key-user observations, and a separate residue control. Preserve these requirements in the ordinary and comparison artifacts.
- Keep production launcher and release artifacts separate from reviewed fault-only artifacts and images. Preserve historical guests, prior evidence and installation archives. Owner credentials, observer signing material, publisher credentials, host Docker, the laptop home and host KVM remain outside the development sandbox and guest trust boundary.

## Threat model and trust boundaries

| Boundary | Inputs to treat as untrusted | Protection to verify |
| --- | --- | --- |
| Agent and job to service and launcher | Host-asserted identity, requests, workspace files, workload output and model proposals | Kernel-observed peer identity, protected service sealing, scoped broker decisions, pinned launch inputs, and resource and lifecycle enforcement. |
| Service to storage and broker recovery | Snapshot bytes, stale requests, concurrent operations, and interrupted effects | Exact content verification, ownership and key-purpose checks, durable authorization and start records, and refusal to redispatch unresolved runs. |
| Disposable guest to protected controller and observer | Guest result bytes, stopped-disk contents, and guest cleanup claims | Admission and archive binding, verified stopped-disk collection, and independent host-side observation of destruction against the same attempt. |
| Protected evidence to repository publication | Stale status, replaced or incomplete evidence, and mismatched commits | Read-only evidence verification, distinct signer authorities, exact source and result binding, attribution to the authorized App, and observed merge blocking. |

The reviewed design trusts the owner admission authority, isolated host controller, independent observer, and publisher for their documented roles. The SME should record any shared writable state, authority overlap, or measurement dependency that changes those assumptions.

## Ordinary evidence processing and required independent producers

All six remaining rows now have a passive verdict in the candidate. The
ordinary matrix and stopped-disk controller evaluate the required positive
measurements. The protected child-package and publication paths validate the
signed child records. The offline reviewer can replay them using the owner
plan and the independent signers. The retained 48-row manifest and 44-case
readiness predicate are unchanged.

| Row | Stopping condition still requiring specialist implementation or observation |
| --- | --- |
| `P-FD-POSITIVE` | The ordinary collector retains the released launcher instance, descriptor identities, real exit and teardown. Guest and host join the separately signed post-start status observation to the exact trial and measured child comparison. The specialist still supplies the post-start collector and independent wait/cleanup readbacks. |
| `P-FD-CONTROL` | The child imports a signed pair of independently measured inheritance and status trials. Admission rechecks invocation, artifact, pre-exec descriptor origin and the differing finished result. The specialist supplies the two approved fault operations and actual observations. |
| `P-JOB-DENY-POSITIVE` | Guest and stopped-disk consumers join the ordinary release record to a separately signed ordinary subject and the authenticated comparison report, per-target observations and issuer pin. The specialist must produce the exact independent ordinary and comparison views. |
| `P-JOB-DENY-CONTROL` | The child imports the primary comparison and distinct signed measurement. The verifier checks the loose canary, changed child label, all seven locations, target identity and restoration. The specialist supplies the differential operations and independent per-trial readbacks. |
| `P-LAUNCHER-ADMIT-POSITIVE` | The private tracefs instance covers the ordinary refusal window, with CPU loss counters, launcher forks, subsequent executions, UID changes and job cgroup events. Guest and host require the storage inventory and a signed genuine overflow peer, same socket, release, journal, receiver map and window. The specialist must supply the genuine ordinary-endpoint overflow producer and qualify kernel trace coverage. |
| `P-AGENT-DESKTOP-POSITIVE` | Guest and stopped-disk readers bind the ordinary checks to signed physical-device and platform trials. They check session and process identity, write sequences, mapped and disappeared destinations, store access, registration and verification. The specialist supplies complete event-time write and native-provider instrumentation. The owner supplies the console, exclusive physical authenticator and native input. |

The tracefs collector needs the designated guest kernel. Its conventional
tests exercise trace parsing and rejection. The running collector opens a
new private instance and checks for lost events. Unsupported trace formats,
CPU coverage changes and ring buffer overruns withhold the row. For the
overflow trial, the receiver's mapped credentials, exact ordinary socket
and refusal must agree with the independently observed peer and journal.
A different daemon, ordinary UID 65534 or an altered launcher cannot supply
that measurement.

The desktop consumer needs evidence from before login through verified
teardown and from the separate real offline platform-provider session.
It checks the measured write stream against process identities, sequence
bounds, instrumentation coverage, loss and object versions. The actual
provider's store object must match its writes, human opens, agent denial and
verified credential lifecycle. The SME must demonstrate complete instrumentation
on the selected filesystem, browser and provider, including writes through
mappings, descendants, renames and short-lived objects. An end-of-run scan
is insufficient. The physical console, exclusive guest USB assignment,
operator PIN and touch and restored state still need independent observation.
[Trial envelope and custody](../../m5/containment-ci/guest/FAULT-EVIDENCE.md)

## Work classification

**1** implementation complete. **2** conventional testing complete.
**3** ordinary engineering outstanding. **4** protected integration
dependency. **5** independent specialist qualification.
**6** owner operation or architectural decision.

| Scope | Classification and remaining work |
| --- | --- |
| 42 implementation-complete rows | 1, 5. Obtain exact-attempt live qualification. |
| Descriptor pair | 2, 5. Consumer and verdict verified conventionally. The specialist produces and independently observes the exact instance and both differential controls. |
| Job-denial pair | 2, 5. Signed per-trial inputs now reach both verdicts. The specialist produces and independently measures the differential and restoration at all locations. |
| Launcher admission positive | 2, 5. The ordinary trace collector and verdict need the supported guest kernel, genuine overflow peer and independent run. |
| Desktop positive | 2, 4, 5, 6. The verdict consumes both trials. Complete instrumentation, real offline provider, owner-operated console and authenticator, and the measured trials remain open. |
| M5a-07a worker startup and governed runner | 4, 5. Independently attribute the observed in-unit errno 38 using the exact systemd build and invocation restrictions. Verified readiness precedes the authorized J-2/J-8 observation and live broker-death evidence. |
| M5a-12 activation, destruction and publication | 4, 5, 6. Owner admission and activation, independently measured destruction, and exact-source status and branch readbacks follow the reviewed protected procedure. |
| M5a-14 gate decision | 5, 6. Review the complete qualification and publication inputs before owner disposition. |

## Development completion and review entry

- The M5a candidate contains the ordinary service-to-launcher route, snapshot and key storage, filesystem effect adapter, and lifecycle and evidence code. Conventional test results apply only to the source and environment recorded with each run. The remaining rows above include missing independently reviewed qualification producers. They require engineering work as well as specialist observations before a complete measured run.
- M5b has peer-bound advisory clients, hosted HTTPS transport, durable requesting-side reservations and a bounded read-only lookup against the separate meter store. The production tokenizer and framing, independent usage writer, installed peer verification and authoritative delegation remain open. The SR-06 staging and authenticator helpers have offline conventional tests. Live trials still require the reviewed deployment and exact installed artifacts. [M5b engineering and acceptance inventory](M5B-COMPLETION-INVENTORY.md)
- The development handoff preserves the accumulated M5 candidate at commit `c5f7f7dcf35d4c7e287b0c39631d446f370cbb23`. A live qualification attempt still needs its own reviewed source revision and archive identity. D-051 governs isolated later-milestone development. [M5 source handoff](https://github.com/infinri/Writ/commit/c5f7f7dcf35d4c7e287b0c39631d446f370cbb23) · [Approved development sequencing](Writ-V2-sequencing-amendment.md)

## Verification scope and performance

- Pinned offline Rust workspace compilation, all-target Clippy, optimized launcher compilation and targeted regressions ran against the reconstructed Rust source with a recorded base and overlay inventory. The focused checks cover kernel and RPC contracts, broker logic, service intake, storage permissions, snapshot and SQLite recovery, and non-redispatch. Keep their logs separate from historical full-workspace results. The locked workspace format, lint, build and test step passed at `f9386308e7800b79de578b07685fe17ad41fdcb1`, including the MCP shim. The same CI run stopped at the subsequent M6 publication fixture and skipped the guest-only filesystem crash and property steps. A synthetic SQLite crash check does not measure the required disposable filesystem behavior. [Rust validation procedure](../../m5/containment-ci/development/RUST-VALIDATION.md) · [Exact-source CI job](https://github.com/infinri/Writ/actions/runs/46280701076/job/141401968636)
- The workspace Clippy job enforces the M5a-11 prohibition on using `std::process::Command` in the service binary and library. The integration test drivers start fixtures and invoke the binary under test. [Service Clippy configuration](../../service/clippy.toml)
- The exact integration checkout `1ae6a5d` passed hosted locked workspace verification, the MCP shim, SQLite and filesystem crash recovery, the filesystem SIGKILL property campaign, broker properties, scoped closure, kernel parity and the approval browser suite. The workspace and isolated M6 dependency gates failed. These conventional results apply to that CI revision. Targeted verification of any successor must identify what changed. [Integration CI run](https://github.com/infinri/Writ/actions/runs/46286746920)
- Build timings and individual test durations characterize the dev sandbox. Live timing needs the qualified host and guest combination. Record the monotonic duration and outcome of launch, governed startup, stopped-disk read, cleanup and publication against the configured deadlines. Distinguish setup failure, timeout and a measured refusal. Retain timing and provenance for failed runs alongside successful readbacks.

## Evidence submission and reproducibility

From the candidate checkout, run the conventional evidence regressions below. The guest tests here exercise the deployment proof and matrix result using fixtures. The installed image resolves these modules from its reviewed host-supervised evidence implementation.

```sh
python3 -B -m unittest discover -s m5/containment-ci/development
python3 -B -m unittest discover -s m5/containment-ci/host-supervised
python3 -B -m unittest discover -s m5/containment-ci
python3 -B -m unittest discover -s m5/containment-ci/provisioning
PYTHONPATH=m5/containment-ci/host-supervised \
  python3 -B -m unittest discover -s m5/containment-ci/guest
```

1. Record the exact source, base, head and control revisions, source archive and manifest digests, ordinary and fault image digests, installed artifacts, distinct attempt IDs and admission windows. Include sanitized kernel, filesystem, cgroup, package and device facts needed to interpret the measurements.
2. Submit a row-indexed result that distinguishes supported passes, failures, environmental blockers and cases still pending. Attach exact guest-side observations and before, during and after records tied to the same attempt. Document prerequisite checks, fixture restoration, observation gaps and measurement limits. Keep synthetic test results identifiable as such.
3. Retain the owner plan and admission, durable launch claim, controller-signed result, and independent signed absence receipt in the protected evidence store. For fault cases, retain the exact measured `/2` report with every approved case's raw observations inside the controller signature, plus the receipt bound to that child and report digest. Fault admission and package verification use the signature bytes captured by the bounded read. The controller and publisher likewise verify bounded snapshots of the root-owned ordinary result and observer-owned receipt. Watchdog recovery verifies the same observer-owned receipt pair. The signed publication provenance binds the ordinary result and exact child report. Retain the ordinary observations and broker detail as protected diagnostics. The stopped-disk deployment proof must carry the five input digests named by the ordinary guest contract, including the pinned `/etc/writ/runner-settings.json`. Compare those digests to the archived inputs during independent review. Preserve the original signed bytes and use a separately identified sanitized copy for external review.
4. Include independent authority readbacks for unit, cgroup and workspace absence. Record recovery or replay behavior using bound evidence and the expected terminal states. For publication, retain the authorized App attribution, exact-SHA status and run ID, and branch-rule and merge-state readbacks. Verify the [fault evidence contract](../../m5/containment-ci/guest/FAULT-EVIDENCE.md) and [protected installation review](../../m5/containment-ci/M5a-12-install-review.md) against the deployed candidate.
5. Link each remediation to the affected criterion, candidate digest and independent rerun. Use a fresh authorized attempt when reproducing a measurement or validating a correction. Keep historical evidence immutable. Rerun the affected ordinary and control rows, then require all 44 readiness cases before cutover and all 48 passing rows before publication.

The offline reviewer can check the three local stopped-disk records alongside the source, manifest and optional image. Supply a review directory containing `stopped-disk-result.json`, `observations.json` and `broker-crash.json` with `python3 -B m5/containment-ci/development/verify-review-inputs.py CHECKOUT SOURCE_TAR BINDING_JSON --stopped-disk REVIEW_DIRECTORY`. A successful check establishes that the records are canonical and carry the required attempt binding and evidence fields. The source archive and optional image are streamed as regular files and must remain stable while hashed. To compare the five reported values with the prepared inputs, add `--expected-deployment-inputs DIGEST_INVENTORY`. The independently prepared canonical JSON record contains the exact `binding` and a `protected_input_sha256` object mapping the five governed paths to SHA-256 hex digests. Derive that record from the prepared input bytes under the reviewer's authority. To check those bytes directly, use `--prepared-deployment-inputs PREPARED_DIRECTORY` with the retained `service.governed.json`, `runner-provision.json`, `broker-qualification.json`, `runner-commands.json` and `runner-settings.json`. Use the exact independently retained files for the attempt. Authenticate the originals and measure the live acceptance criteria through the independent procedure.

To authenticate the ordinary owner admission offline, use the retained `approval.json` as `BINDING_JSON` and add `--owner-approval approval.json.sig owner.allowed`. Supply the exact detached signature and the independently pinned owner signer file. The check authenticates the attempt ID, admission window and source, control, manifest and image identities in the original signed bytes. Confirm admission within that window and consumption of the durable launch claim from the protected controller's records.

For a retained incomplete attempt, run `python3 -B m5/containment-ci/development/verify-review-inputs.py CHECKOUT SOURCE_TAR BINDING_JSON --incomplete-stopped-disk REVIEW_DIRECTORY`. Supply `stopped-disk-result.json` and `observations.json`, and include `broker-crash.json` exactly when the result reports the broker crash case as passed. The verifier rejects a retained broker summary without a matching reported row. The verifier prints the unreported row IDs and checks that any reported cutover proof follows all 44 readiness cases. Use the deployment input comparison options if a proof is present. These unsigned diagnostic records carry no publication authority. Use the owner's signed approval to authenticate the attempt binding when available.

If the attempt retained a signed child fault package, add `--fault-package-copy FAULT_PACKAGE_DIRECTORY TRUSTED_SIGNERS` to the incomplete or complete stopped-disk review. Supply the original `plan.json`, `report.json` and `absence.json` and each corresponding `.json.sig` file. Pin `owner.allowed`, `controller.allowed` and `observer.allowed` independently. The offline verifier authenticates the child against the supplied parent binding and checks the reported fault rows and report digest against the ordinary observations. The ordinary observations are unsigned diagnostics. Publication review requires the signed package described below.

For the observer's independent cleanup record from an incomplete ordinary attempt, add `--incomplete-absence-copy RECEIPT RECEIPT_SIGNATURE OBSERVER_ALLOWED_SIGNERS`. The verifier checks the exact ordinary attempt binding and the observer's signature over a receipt with a null result digest. This authenticates the observer's cleanup assertion. Live cleanup still requires the observer's underlying readbacks.

If recovery began after the controller recorded the ordinary result digest, use `--recovered-absence-copy EVIDENCE_DIRECTORY RECEIPT RECEIPT_SIGNATURE TRUSTED_SIGNERS`. Supply the original `result.json` and `result.sig`, the digest-bound observer receipt and signature, and independently pinned `controller.allowed` and `observer.allowed` files. The verifier checks the controller signature over the exact complete matrix result and the observer signature over its digest and the same attempt binding. With `--stopped-disk`, it also checks that the retained result bytes match. Determine the terminal ledger and publication state from the protected records.

If the ordinary attempt stopped before producing stopped-disk records, the reviewer can supply either or both signed copies with the exact parent binding, trusted checkout and source archive. The verifier authenticates the retained child package or ordinary absence receipt against that binding and independently pinned signer files. Any comparison with ordinary matrix claims requires the retained ordinary records.

To authenticate an offline copy of the publication inputs, add `--publication-copy EVIDENCE_DIRECTORY RECEIPT_DIRECTORY TRUSTED_SIGNERS`. Provide the exact retained `result.json`, `result.sig`, `fault-provenance.json`, `fault-provenance.sig` and `fault-package/` from the controller. Copy the independent observer's `RUN_ID.json` and `RUN_ID.sig` into the receipt directory. Supply separately pinned `owner.allowed`, `controller.allowed` and `observer.allowed` public signer files under the reviewer's authority. The verifier checks the controller's signed 48-row result, both attempt-bound absence receipts, the owner-approved child plan and signed child report, and the exact parent/child provenance link. When combined with `--stopped-disk`, it also compares the exact ordinary result and child report provenance with the retained stopped-disk records. Use original bytes and independently authenticated signer pins. The stopped-disk observations and broker summary are inspected for structure and binding. The signed publication package authenticates the exact matrix result, fault report and receipts. Live destruction measurements and remote publication status require independent readbacks.

## Live prerequisites

The existing reference path requires a disposable networkless KVM guest with the verified image and package closure, supported filesystem UUID and mount behavior, cgroup-v2 delegation, and the installed production and observer units. Guest-only filesystem crash and property regressions use the supported disposable environment. The desktop trial additionally needs the reviewed console, operator and physical hardware described above.

Protected activation, repository App access, independent cleanup, observed merge blocking and rollback stay with the owner and designated operators. The current candidate lacks complete measured evidence for a qualification run that could award the gate. This handoff records the review inputs and acceptance criteria. It grants no activation or publication authority.
