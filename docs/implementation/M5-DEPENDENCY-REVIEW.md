# M5 dependency review (M5a-00, M5b-02; D-045, D-047)

Status: **research complete 2026-11-15; Tokio `signal` adopted in M5a-11 (2026-11-16); `rustix` features adopted per crate in M5a-03..M5a-09; `rmcp` not adopted.** Each adoption happens in the task that needs it, with the gate (`kernel/tools/check_deps.py`) at 0 problems and the allow-lists updated exactly. Raw outputs: [`m5-deps/`](m5-deps/) (selected; complete set kept outside the repository by the researcher).

## 1. RSA recheck (D-041 DR-3, D-045)

- `rsa` 0.10.0 published 2026-11-08 (patched for RUSTSEC-2023-0071); `crypto-glue` 0.2.2 (2026-10-08) is still the newest and requires `rsa ^0.10.0-rc.18` with feature `sha2`, which 0.10.0 removed; upstream fix `kanidm/crypto-glue` PR #49 open and unmerged; webauthn crates still 0.6.2.
- `cargo update -p rsa --precise 0.10.0`: fails (exit 101, missing `sha2` feature); `cargo update -p crypto-glue`, `-p webauthn-rs`: no change ([task1-cargo-update.txt](m5-deps/task1-cargo-update.txt)).
- OSV: `rsa` 0.10.0-rc.19 RUSTSEC-2023-0071 (fixed 0.10.0); `rsa` 0.10.0, `crypto-glue` 0.2.2, `webauthn-rs`/`-core` 0.6.2 none ([osv-task1-summary.txt](m5-deps/osv-task1-summary.txt)).
- **Outcome:** DEVELOPMENT-ONLY exception continues; release eligibility blocked (CO-DEP-01). Recheck when a `crypto-glue` release accepts `rsa` 0.10.x (adoption of 0.10.0 within 14 days needs the security-fix age exception).

## 2. Candidates

| Candidate | Use | Closure effect | Licence / advisories | Status |
|---|---|---|---|---|
| `rustix` =1.1.6 features `std, process, fs, net, thread, event, pipe, time` (default off) | runner supervisor and fs adapter crates (`net` only where the socket server lives) | no new packages (rustix, linux-raw-sys, bitflags already approved); features widen ([task2a-lock-diff.txt](m5-deps/task2a-lock-diff.txt)) | already approved licence; none | within D-045 M5-D4 (rustix process/fs features through review); adopt in M5a containment and fs adapter tasks |
| `tokio` =1.54.1 feature `signal` in `writ-approval-server` | graceful shutdown (M5-D16) | new package `signal-hook-registry` 1.4.8 (MIT OR Apache-2.0, 2025-12-25, no OSV); `errno` built on Linux ([task2b-lock-diff.txt](m5-deps/task2b-lock-diff.txt)) | none | **ADOPTED in M5a-11** (see below) |
| `rmcp` =3.9.0 features `server, transport-io` (no `macros`) | M5b Claude Code MCP tool path (M5-D9), separate adapter crate | 4 new packages (`rmcp`, `pastey`, `schemars_derive`, `serde_derive_internals`), several locked-unbuilt packages become built (chrono, schemars, indexmap 2, futures family) ([task2c-rmcp390-ws-review-linux.txt](m5-deps/task2c-rmcp390-ws-review-linux.txt)) | **`rmcp` licence Apache-2.0 (approved specifically for 3.9.0 under D-047)**; 3.8.0 has RUSTSEC-2026-0462 (fixed 3.9.0); 3.9.0 published 2026-11-05 (14 days on 2026-11-19); `build.rs` runs `git config` only inside its own repository; one `unsafe` `fcntl` | M5b; protocol version pinned to 2025-11-25 via `supported_protocol_versions` ([task2c-rmcp390-handshake.txt](m5-deps/task2c-rmcp390-handshake.txt)); adoption awaits the refreshed exact dependency review and gates |

**Tokio `signal` adoption (M5a-11, 2026-11-16).** `writ-approval-server` and `writ-service` each depend on `tokio = "=1.54.1"`, default features off, `rt` and `signal` only (J-0); the lock diff equals the researched one (one new package, `signal-hook-registry` 1.4.8, checksum `c4db69cba1110affc0e9f7bcd48bbf87b3f4fc7c61fc9155afd4c469eb3d6c1b`, dependencies `errno` 0.3.14 and `libc` 0.2.191, both already approved). Both members' allow-lists list the Tokio closure with exact versions and checksums (copied from the reviewed `writ-approval` entries, plus `errno` and `signal-hook-registry`). **Feature unification (lead record, as J-0 asked):** the gate has no per-member feature scoping, so `signal` is removed from `approval/deps-allowlist.json` `forbidden_features.tokio` and replaced by source rules in `kernel/tools/check_deps.py` (`source_rules`, with unit tests): every `.rs` file of `writ-approval` must not use `tokio::signal` (nor a glob import or rename of `tokio`) and its manifest may enable only `rt`, `net`, `time`; every `.rs` file of `writ-broker` must use `rustix` only through `rustix::time` and its manifest may enable only `time`. Gate with OSV: 0 problems (the recorded `rsa` development-only advisory stays visible).

Constraint found: `std` pidfd process creation is unstable on Rust 1.99.1 and `pre_exec` is unsafe ([task2a-std-pidfd.txt](m5-deps/task2a-std-pidfd.txt)), so with `unsafe_code` forbidden, child-side session, prctl and cgroup placement come from bubblewrap or systemd (`systemd-run` transient units), and descendant cleanup relies on `cgroup.kill` in a delegated subtree, not on process-group signals.

## 3. Host facts (this workstation, read-only; not the reference image)

Ubuntu 24.04.3 LTS, kernel 6.17.0-40-generic, systemd 255, bubblewrap 0.9.0 (not setuid), cgroup v2 with `nsdelegate` and `cpu memory pids` delegated to the user manager, openat2 `BENEATH|NO_SYMLINKS|NO_XDEV`, `statx` mount id, `pidfd_open`, `waitid(P_PIDFD)` and `SO_PEERCRED` working, Landlock ABI 7. **`kernel.apparmor_restrict_unprivileged_userns = 1` with no bubblewrap AppArmor profile: unprivileged user, PID and network namespaces fail** (`bwrap --unshare-user`: "setting up uid map: Permission denied") ([task3-host-facts.txt](m5-deps/task3-host-facts.txt), [task3-ns-landlock.txt](m5-deps/task3-ns-landlock.txt)). The readiness probe must detect this and refuse governed jobs; the reference image must provide namespace access for bubblewrap in a reviewed way (see section 4).

## 4. Decisions and remaining adoption gates

1. D-047 approves Apache-2.0 for `rmcp` 3.9.0. Use the documented security-fix release-age exception if adopting within 14 days. RustSec identifies 3.9.0 as the first patched release for [RUSTSEC-2026-0462](https://rustsec.org/advisories/RUSTSEC-2026-0462.html). The selected stdio server excludes the affected HTTP-client features. Keep the pin on the patched release and record the exception if needed at adoption.
2. Reference-image namespace policy on Ubuntu 24.04: **lead decision (M-5, [M5-INTERFACES](M5-INTERFACES.md) J-9):** `kernel.apparmor_restrict_unprivileged_userns = 1` stays set; the AppArmor profile granting `userns` attaches only to a private bubblewrap copy at `/usr/local/libexec/writ/bwrap` (`root:writ`, 0750, digest pinned), not to `/usr/bin/bwrap`, so the service can use namespaces and the agent cannot (probed: P-AGENT-USERNS). Disabling the restriction system-wide and a setuid bubblewrap are not used. D-046 H-2 requires a separate job identity through the constrained launcher (J-11). The launcher path uses the private copy with the job group (see the reference-VM setup).


## 5. Exact archive inspected by the lead (2026-11-17)

- The registry archive `rmcp-3.9.0.crate` has SHA-256 `d24a7e92f4bcaa36b97fa93c4fa7ca8f3e669eced949345b3462dba333c7f909` and declares source revision `5596a8a0bba2a1ec5519cc855cdadf23e4dcecdc`. It contains the Apache-2.0 licence file. Carry it and inspect exact resolved packages for notice obligations at adoption.
- With defaults off, `server` still enables `transport-async-rw`, `schemars`, `pastey` and `uuid`. `transport-io` adds Tokio `io-std` and `net`; the codec and async I/O edges are active. The base dependencies include `futures`, `indexmap` with serde, `serde` with derive and rc, `serde_json`, `sha2`, `thiserror`, `tokio` with sync, macros, rt and time, `tokio-util` and `tracing`. Inspect activated build and proc-macro edges as part of the lock review.
- The packaged `build.rs` checks two ancestors above the package for both `.githooks` and `.git`. Only on that path does it call `git config core.hooksPath .githooks`. Use the checked registry package through Cargo with those directories absent above it. Re-review if vendored or built as a source checkout.
- Advertise the reviewed `2025-11-25` version explicitly and configure the SDK's accepted versions to that single value. Test wire negotiation, unsupported revisions and initialization gating before exposing tools. See the [D-047 candidate refresh](m5-deps/d047-rmcp-review.md) for the stateless path that needs an adapter guard. Treat client info, transport connection and host assertions as untrusted for approval. Dependency isolation and a fresh candidate lock, notices, SBOM and advisory review remain adoption gates.
- The fresh candidate resolves 61 Linux normal/build packages and 24 additional target packages. The lead independently rehashed all 61 Linux archives against the candidate lock and checked the selected manifest and build script. Live OSV returned [RUSTSEC-2026-0543](https://rustsec.org/advisories/RUSTSEC-2026-0543.html) on `chrono` 0.4.45, activated directly by the selected package and through `rmcp server → schemars/chrono04`. RustSec classifies it as unmaintained and lists no patched versions. Hold adoption for an explicit advisory disposition or a reviewed resolution that removes that edge. The age exception for the `rmcp` security fix does not disposition the transitive advisory.

D-048 permits the exact Chrono advisory only in the existing lockfile-only state. The gate verifies absence from the all-features build graph. The MCP candidate activates Chrono and cannot qualify under D-048. See E-089.

## Candidate compatibility at 7a249310

The baseline and two scratch trials used Rust and Cargo 1.99.1, the previously
verified archives and the authenticated candidate locks. Each independently
resolved lock and four feature-tree fingerprints matched the runner. The
[review record](m5-deps/7a249310-candidate-review.json) lists the exact registry
delta, licences, archive checksums, all fifteen fingerprints and fresh OSV
results. It also lists every added or removed package in the standalone and
combined member graphs, including the all-features test graph. The branch's production dependency policy continues to enforce the
approved baseline.

| Exact lock | Registry identities | Live OSV findings |
| --- | ---: | --- |
| Baseline | 270 | RSA 0.10.0-rc.19 (GHSA-c38w-74pg-36hr and RUSTSEC-2023-0071), Chrono 0.4.45 (RUSTSEC-2026-0543) |
| RSA | 270 | Chrono 0.4.45 |
| Combined RSA and MCP | 274 | Chrono 0.4.45 |

**Compatibility.** On each trial the real approval, approval-server, SQLite
ledger and MCP shim unit and integration binaries reported 364 passes and
five ignored cases. The first documentation runs encountered missing crate
metadata in a shared build cache. Both clean-target retries passed, including
four compile-fail documentation tests per trial. Strict all-target Clippy passed
for the four selected packages in each configuration. These suites included synchronized passkey registration and
authentication, counter and backup flags, invalid origins and signatures,
approval consumption races, unknown-commit recovery, refusal audit, protocol
handshake and forwarding. Five additional tests from the authenticated RSA
0.10.0 crate's RFC 8017 integration suite passed with both PKCS#1 v1.5 and
PSS enabled. They exercise signature representation, exact length and range
checks. Writ's registration policy still admits ES256. These trials do not
measure side-channel resistance.

Separate binaries exercised baseline → combined → baseline and the reverse.
Each reopened a SQLite BLOB store of verifier-produced credential and opaque
in-flight ceremony bytes. The receiving version completed registration and
assertion, refused incorrect origins and non-increasing counters, and returned
updated credential material accepted by the originating binary. The
authenticator was a synthetic ES256 test device. The retained result digest
is `9fa5ce6d002ad098f0aab28b73e18e8e6973959bd49542d7306a8653b6928506`.

**Security review.** The stable RSA release documents constant-time modular
exponentiation and is the fixed release identified by OSV. The crypto-glue
update also changes the password hashing stack and reorganizes its RSA,
ECDSA and certificate modules. The combined shim preserves the server and
async-RW features with defaults disabled. Version 3.12.1 changes stdio
oversize handling, bootstrap notification handling and response draining.
Its build script retains the checkout-only Git hook configuration conditional.
Review the exact features even where package versions stay fixed. The
unchanged release gate reported 114 problems on the combined scratch trial,
including allow-list changes, newly built packages previously classified
as unbuilt, and the remaining advisory. That count is gate diagnostics,
not the number of advisories. The combined release build resolved 238
registry packages and the combined test build 246. The all-features tree
confirmed that Chrono was unbuilt. The approval configuration contains no
OpenSSL library. MCP remains outside the kernel, broker and service graphs.

**Permanent Chrono remediation.** The authenticated WebAuthn index ends at
0.6.2. Its core, protocol and attestation packages request serde_with
with base64 and macro support and leave its defaults enabled. All ten
tested selections from 3.16.1 through 3.25.0 retain Chrono in the lock.
The combined build removes the shim's Chrono edge. Its sole remaining
lock parent is serde_with 3.24.0. The live OSV range starts at 0.0.0-0
and lists no fixed release. The older WebAuthn 0.5.5 core requires
OpenSSL, contrary to D-041 DR-1. A local manifest patch conflicts with
D-049. A new authenticator implementation would require a reviewed safe
ceremony API, persistent credential and in-flight state compatibility,
authenticated sources and independent authentication review. The supplied
inputs establish no such replacement. A further registry refresh from this
sandbox received a local network-policy denial. Use the existing authorized
acquisition path when a compatible upstream change is identified.

**Release age.** Seven changed registry identities were younger than 14
days on the OSV response date. The recorded timestamps cover crypto-bigint
0.7.12, ctutils 0.4.9, crypto-glue 0.2.3, rmcp 3.12.1 and the three Jiff
1.1.0 crates. Stable RSA requires crypto-bigint >=0.7.11 within 0.7.x. The
authenticated 0.7.12 requires ctutils >=0.4.8 within 0.4.x. The older
authenticated versions fail these requirements. Jiff replaces the compiled
Chrono path in the scoped MCP configuration. Apply D-032's documented
security-fix age rule only to this reviewed remediation closure. The youngest
archive reaches 14 days on December 21 at 05:56:18 UTC.

**Consolidated owner decision.** For development adoption of the recorded
combined lock, review the authentication dependency changes and the following
package-specific licence and scope decisions at the hashes in the review
record. D-041, D-042 DR-5 and D-047 restrict the current approvals.

| Member | Packages | Requested disposition |
| --- | --- | --- |
| Approval | crypto-glue 0.2.3 | MPL-2.0 for the replacement version, including its corresponding-source obligations |
| MCP shim | rmcp 3.12.1 and unicode-general-category 1.1.0 | Apache-2.0 for these exact versions |
| MCP shim | jiff, jiff-core and jiff-static 1.1.0 | MIT option of Unlicense OR MIT |
| MCP shim | tinyvec 1.13.3 | MIT option of Zlib OR Apache-2.0 OR MIT in the normal shim closure |
| MCP shim | unicode-normalization 0.1.26 | Extend D-042 DR-5's test-only scope to this normal shim dependency, retaining its (MIT OR Apache-2.0) AND Unicode-3.0 terms |

The scope includes the exact replacement graph fingerprints, package ages,
approved target and feature boundaries. The combined trial builds no Chrono
and cannot invoke the built-Chrono exception. Preserve D-049's exact original
scope, fingerprint evidence and expiry. Under the existing locked-only condition
the release gate must still refuse. After authorization, update the exact
allow-lists, notices and corresponding-source records, retain the restriction
on MCP in trusted members, and repeat every gate on the integrated source.
D-049 on the current branch expires at the start of 2026-12-18 UTC.

### Integrated owner disposition

D-064 records the owner's development approval of the combined lock and
the eight package-specific licence dispositions above. The previous
candidate gate diagnostics describe the trial against the previous
allow-lists. The integrated gate checks the approved replacement inputs.
Release continues to require remediation of the locked Chrono finding.
[Owner decision](DECISION-LOG.md#d-064--owner-approval-for-the-exact-combined-rsa-and-mcp-development-lock)

Fresh integrated-source verification reproduced all five approved fingerprints.
Strict workspace Clippy and formatting passed. The approval, approval-server,
SQLite ledger and MCP shim suites passed 364 unit/integration cases and four
compile-fail documentation cases, with five ignored. Five RSA RFC 8017
regressions passed. The integrated verifier exchanged persisted credentials
and open ceremonies with the baseline verifier in both directions using the
synthetic ES256 authenticator. The live development gate generated the SBOM
with zero problems. Release mode reported exactly one problem,
RUSTSEC-2026-0543 on locked Chrono 0.4.45. The combined release-build graph
contains 238 registry identities and the test-build graph contains 246.

### CO-DEP-01 replacement at 375ef4a

The prior refusal at `da89bbb` applies to the D-065 lock. The replacement
uses the authenticated crates.io archive of serde_with 3.24.0, SHA-256
`df9adc193c780ef8f159aee8b61e2d5801aaa555e6eb0947fe45530ec506296f`.
Its recorded upstream Git revision is `35ac84c8faf34d6822991bbf2397056994c9208b`.
Of the 164 shipped files, 156 match the archive byte for byte. The source
changes remove the optional Chrono module, its conditional schema and
duration support, examples and tests. The derivative carries a standalone
manifest and both upstream licence texts. The three WebAuthn consumers keep
their exact 0.6.2 registry checksums.

| Reviewed input | SHA-256 |
| --- | --- |
| Complete Cargo.lock | `f373b68e2afa866e93ff5985de81a19193c94f91070ff3314353f9d4bb29c39a` |
| Vendored file paths, Git modes and content hashes | `6707c6c0fc48a59b01156b5da02b568b92223763cab01cc8dfebd8e6ebd98711` |
| Derivative source tar at implementation commit 375ef4a | `e011fde6c0f63d6ba8a2a069070e1f143a8bcafb323f755862ccddd08510b273` |

The lock reproduces the reviewed trial. All four D-065 shim graph hashes
reproduce. The combined all-target normal/build closure has 238 packages
and the test closure has 246. The full lock and the all-features graph omit
Chrono. Both the development and release gate passed with zero problems.
On December 15, 2026 UTC, the OSV batch covered 260 registry identities,
the derivative and its upstream base. All 262 results were empty.
D-048 and the December 18 00:00 UTC D-049 expiry keep their original scope.

The approval and approval-server suites passed 56 tests. In both directions,
the baseline and candidate verifiers consumed each other's persisted credentials,
open registration and authentication states, and updated credential material.
The dependency gate checks the source tree before accepting the path package.
The release assembler matches the selected service build to the locked package,
the reviewed SBOM and the same tree in its Git source archive.
[Maintenance responsibility](../../approval/DEPENDENCIES.md) ·
[Distribution notices](../../THIRD-PARTY-NOTICES.md#webauthn-serialization)

The CI-mode browser suite passed all 40 checks in 25 flows with a Chromium
virtual authenticator and simulated user verification. The release binary
check found the production verifier and excluded the test authenticator.
Strict Clippy passed on both approval crates and all their targets. The
31 dependency-gate tests passed, including source changes, symlinks and
unexpected path resolutions. The live release SBOM SHA-256 was
`c923d9c6d3e0e177835ccdc8615bbfac0c8133dc84c4cad58856a95924bddc20`.
Its 21:53:12 UTC OSV request and response have SHA-256
`0024d51cc78bdc0b243147e17b429b84ad3b0402a1db0b3d9fc15c186a455793`
and `cc903a243725cb33f0f256fde951484280dd3816cfe45f2493e660a1e7a6326e`.
