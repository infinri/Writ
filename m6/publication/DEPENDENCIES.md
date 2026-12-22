# D-051 dependency review

The development lab pins `ed25519-dalek = 2.2.0` with default features disabled and `zeroize` enabled. The verified path uses pure Ed25519 and strict verification with separate signer and public trust interfaces. The supported graph enables no batch, prehash, randomness, serialization or hazard APIs. `curve25519-dalek` resolves with `digest` and `zeroize`. The lab reuses `rusqlite = 0.41.1` without default features and D-023's pinned static SQLite 3.54.1. A disposable example and its tests use the existing ledger and controlled effect store. The root and offline compiler manifests, locks and dependency exceptions are untouched.

This is a separate Cargo workspace. `Cargo.lock` records every registry checksum. The local checker pins both the complete lock and all-target package, edge, licence and feature resolution, then submits every locked registry package to OSV. The root workspace dependency gate still checks the original closures and reports the existing D-048/D-049 and RSA dispositions.

| New to this lock relative to the root workspace | Released | Licence | Activated path |
| --- | --- | --- | --- |
| `ed25519-dalek 2.2.0` | 2025-07-09 | BSD-3-Clause | Strict Ed25519 verification and the example/test signer |
| `curve25519-dalek 4.1.3` | 2024-06-18 | BSD-3-Clause | Edwards group arithmetic |
| `curve25519-dalek-derive 0.1.1` | 2023-10-31 | MIT/Apache-2.0 | Target-specific compile-time backend selection |
| `ed25519 2.2.3` | 2023-10-15 | Apache-2.0 OR MIT | Ed25519 signature type |
| `fiat-crypto 0.2.9` | 2024-05-12 | MIT OR Apache-2.0 OR BSD-1-Clause | Target/config-gated field arithmetic, MIT option |
| `rustc_version 0.4.1` | 2024-08-28 | MIT OR Apache-2.0 | Build script version detection |
| `semver 1.0.28` | 2026-04-04 | MIT OR Apache-2.0 | Build script version parsing |
| `signature 2.2.0` | 2023-11-12 | Apache-2.0 OR MIT | Signature API types |

Confirmed these eight crate versions, publication dates and checksums against their crates.io records. All were unyanked and more than 14 days old. Shared versions retain the root lock's checksums. Reviewed BSD-3-Clause for these two versions within the D-051 development lab, with their exact [Ed25519](licenses/ed25519-dalek-2.2.0.txt) and [Curve25519](licenses/curve25519-dalek-4.1.3.txt) licence and copyright notices. This review does not change any root allow-list or grant production adoption. Existing shared dependency notices remain in the [root inventory](../../THIRD-PARTY-NOTICES.md).

The OSV query returned no advisories for the lab lock. The selected versions include the RustSec fixes for [double-public-key signing](https://rustsec.org/advisories/RUSTSEC-2022-0093.html) and [scalar subtraction timing variability](https://rustsec.org/advisories/RUSTSEC-2024-0344.html). The lab uses no advisory exceptions. In particular, neither the MCP SDK nor Chrono is present in this lock.

```sh
cargo tree --manifest-path m6/publication/Cargo.toml --locked --target all -e normal,build,dev,features
python3 m6/publication/check_dependencies.py
python3 kernel/tools/check_deps.py --osv --sbom /tmp/writ-root-sbom.json
```

## RUSTSEC-2026-0620 disposition for review

Run [46286746920](https://github.com/infinri/Writ/actions/runs/46286746920)
reported the advisory ID. It used the live OSV API and did not retain the
batch payload or a database revision. Follow-up
[46293952316](https://github.com/infinri/Writ/actions/runs/46293952316)
recorded the package and advisory response. OSV reported record modification
time `2026-11-29T16:45:02.223195995Z` and fixed version `5.1.0`.
The independently inspected [RustSec source at its exact Git revision](https://github.com/RustSec/advisory-db/blob/ea5dfbd1213db9152043a034f2838f9cbf7a2585/crates/curve25519-dalek/RUSTSEC-2026-0620.md)
classifies it as a crypto failure and supplies no CVSS rating.

The locked publication path is `writ-policy-publication-lab → ed25519-dalek
2.2.0 → curve25519-dalek 4.1.3`. The M6 management lab reaches it through
publication and directly through its optional fixture signer. Both isolated
locks select 4.1.3. The root production lock contains neither dalek crate.
The advisory describes incorrect elliptic-curve arithmetic limited to the
affected backend. For the Ed25519 operation used here, it identifies a
possible refusal of a valid signature. With 4.1.3 the affected backend
requires a nightly compiler and compatible AVX-512 hardware. The repository
pins stable Rust 1.99.1 for the supported build. Treat the locked finding
as open and retain the gate while reviewing the upgrade.

The [2.2.0 Ed25519 manifest](https://github.com/dalek-cryptography/curve25519-dalek/blob/8016d6d9b9cdbaa681f24147e0b9377cc8cef934/ed25519-dalek/Cargo.toml)
requires curve25519-dalek major 4. The
[3.0.0 Ed25519 manifest](https://github.com/dalek-cryptography/curve25519-dalek/blob/07bef73ff85998a206cd2cea7f2605c801d0d1c9/ed25519-dalek/Cargo.toml)
requires a compatible version starting at 5.0.0. Review a coordinated
candidate resolving to curve25519-dalek 5.1.0 or later, with the exact
registry release, archive hashes, supported feature graph, licenses,
SBOM and advisory results for both isolated locks. Review API and feature
changes affecting strict verification, signer separation, zeroization
and serialized signatures. Replay both fixed signing vectors, denial,
quorum, rollback, restart, management and publication tests before
approving new fingerprints. A different cryptographic library would
require equivalent review of these same properties and two-lock
compatibility. Preserve the stable-toolchain constraint during review.

### Candidate sourcing and replay

The upstream Git tag `ed25519-3.0.0` resolves to
`07bef73ff85998a206cd2cea7f2605c801d0d1c9`. Its package declares
BSD-3-Clause, Rust 1.85 and edition 2024. With defaults disabled, retain
`zeroize`, which also enables the curve crate's `zeroize` feature. The
manifest requests the curve crate's `digest` feature and moves the
Ed25519 signature type to `ed25519` major 3 and hashing to `sha2` 0.11.
The tagged source retains the strict verification and key constructors
used by both labs. The `Signature` public type comes from the new
`ed25519` dependency. Compilation and the fixed wire vectors must verify
its byte-level compatibility. The fetched tag list has
`curve25519-5.0.0` but no `curve25519-5.1.0`. The advisory's fix
boundary requires confirmation against actual authenticated registry
releases before choosing the candidate curve version.

In an authorized registry environment, use a separate worktree at the exact
review source. Change both exact Ed25519 entries together, keeping default
features disabled. After confirming an unyanked compatible stable curve
release at or above 5.1.0, resolve both isolated locks. Use
`cargo update --manifest-path MANIFEST -p curve25519-dalek --precise VERSION`
if needed to select the same reviewed release in both. Preserve the registry
package checksums, original package archives, required notices and transfer
digest using the [authenticated handoff procedure](../../m5/containment-ci/development/RUST-VALIDATION.md#integration-dependency-supplement).
A tag fetch establishes source metadata only. Use the registry locks and
matching original archives for the build.

Commit the proposed manifests and locks on the evaluation branch, then run
the following from the integration source using pinned Rust 1.99.1 and
SQLite 3.54.1-r2. Set the candidate checkout and output directory to absolute
paths. The output includes both lockfiles, resolved package sources,
licenses, features and edges, exact fingerprints and raw advisory query
receipts for both isolated graphs.

```sh
python3 m6/publication/record_dependency_candidate.py "$candidate" "$evidence"
cd "$candidate"
cargo clippy --manifest-path m6/publication/Cargo.toml --locked --all-targets -- -D warnings
cargo clippy --manifest-path m6/management/Cargo.toml --locked --all-targets --all-features -- -D warnings
m3/tools/run-with-clean-fds.sh cargo test --manifest-path m6/publication/Cargo.toml --locked
m3/tools/run-with-clean-fds.sh cargo test --manifest-path m6/management/Cargo.toml --locked --all-features
m3/tools/run-with-clean-fds.sh cargo run --manifest-path m6/publication/Cargo.toml --locked --example disposable
```

Retain the fixture-specific authenticated management replay from the
repository's CI definition, including the evaluator and waiver paths.
Compare package checksums and features against the reviewed locks, and verify
both fixed vectors, strict verification, signing/trust separation, quorum,
rollback, restart, management and publication. The recorder provides review
inputs for an independent disposition. The integration enforcement gate's
fingerprints and advisory policy remain pinned.

This sandbox's requests to `crates.io`, `index.crates.io` and
`static.crates.io` returned explicit local-rule denials. Baseline locks
remain in use, with SHA-256
`a45cbdf020655444dcd54e6b7d76b09da54a907e4b7e68d4e06b21dc716120f5`
(publication) and
`76084f48c801482ec1c5fc6aa5cfb69c54ad710382c61d3c829e2fdc579d1db8`
(management). Candidate archive hashes, release licenses, API verification
through compilation, and behavioral results remain pending the approved
handoff.

## Verified owner evaluation candidate

The owner handoff supplies commit
`bb9c082973fc1d88993b20a7d9f86ac1ae907c37` with two coordinated isolated
locks for stable `ed25519-dalek 3.0.0` and `curve25519-dalek 5.1.0`.
The archived registry records mark both unyanked and match the lockfile
checksums and original crate bytes. The isolated graphs share the same
44 registry packages. The refreshed fixture seals bind the proposed locks
and exact synthetic replay. The candidate is on a separate evaluation
branch for independent review and live OSV evidence.

Curve25519 5.1.0 was published 2026-11-29 at 06:38 UTC. D-032 permits a
documented release-age exception for a necessary security fix. The fixed
version is the first stable 5.x release identified in the owner transfer
that clears the advisory's stated fix boundary. Apply the age exception
only to consideration of that version for these two isolated development
locks. The dependency gate still requires an exact fingerprint and a clean
live advisory result. Local OSV requests need sandbox network approval.
The candidate does not change the root workspace, protected publication,
or production release authorization.

[Ed25519 licence](licenses/ed25519-dalek-3.0.0.txt) · [Curve25519 licence](licenses/curve25519-dalek-5.1.0.txt)
