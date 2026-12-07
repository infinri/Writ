# Consolidated Rust registry acquisition

The live OSV gate on `d1e3b19e4ab2be8604db3182839bb6afe077bc5a`
checked 270 locked packages and exited 1. Its new finding was
`serde_json 1.0.154` under RUSTSEC-2026-0649 and RUSTSEC-2026-0650.
The locked-input SBOM SHA-256 was
`831f771e1008faa4c5b5c62bc17ccbb5f18732e804437c98038e2a6f40b1bc46`.
The gate also printed the recorded development-only Chrono and RSA
exceptions. [RUSTSEC-2026-0649](https://rustsec.org/advisories/RUSTSEC-2026-0649.html) ·
[RUSTSEC-2026-0650](https://rustsec.org/advisories/RUSTSEC-2026-0650.html)

The sparse index at `index.crates.io:443` and the official archives
at `static.crates.io:443` both returned a local-rule denial in
`writ-agent`. Use authorized access to those two hosts or an authenticated
offline transfer. Keep the official index records and canonical crate
archives for the root remediation and both driver profiles in one handoff.

| Graph | Inputs and review requirements |
| --- | --- |
| Root remediation | Start with exact `serde_json 1.0.157`, the minimum patch for both findings. The upstream tag resolves to `fb0e0849a5f39efdf2847519d762fd130ec9f290`. Canonical archive and index checksum are required. The tag manifest preserves the Rust 1.71 minimum and the same declared dependency families. Update the exact pins in `approval/Cargo.toml` and `m5/mcp-shim/Cargo.toml`, their two allowlists, and the root lock. |
| Neo4j | Compare the existing Query API contract over a Rust HTTP transport with the Bolt driver candidate. The current lock already authenticates Hyper 1.12.0, hyper-util 0.1.21, and Tokio 1.54.1 inputs. Resolve the intended client features and reviewed production TLS closure in the trial lock. Neo4j Labs' stable `neo4rs 0.8.0` and `0.9.0-rc.11` both require Chrono. Evaluation of these drivers needs a separate graph because D-049 restricts the shipped combined graph. Qualify the transport against Neo4j 5.26.32. |
| PostgreSQL | Evaluate synchronous `postgres 0.19.15` against the current synchronous storage contract. Its upstream manifest requires `tokio-postgres >=0.7.19`, `postgres-protocol >=0.6.13`, and `postgres-types >=0.2.15`. Resolve the rest of the closure and the intended TLS profile together. The earlier Debian driver inputs used versions below the RustSec fixes for RUSTSEC-2026-0178, -0179, and -0180. Qualify the new graph against the disposable PostgreSQL 17.12 workload. |

[serde_json upstream release](https://github.com/serde-rs/json/releases/tag/v1.0.157) ·
[Neo4j Query API](https://neo4j.com/docs/query-api/current/) ·
[Neo4j Labs Bolt driver](https://github.com/neo4j-labs/neo4rs) ·
[PostgreSQL driver release](https://github.com/sfackler/rust-postgres/tree/postgres-v0.19.15)

Resolve the candidate graphs separately with pinned Cargo 1.99.1,
record the selected features and target profiles, and retain the exact
manifests and Cargo-generated locks. Include official sparse index
records for the resolved packages and every new or changed canonical
archive. Compute archive SHA-256 and check it against the index and lock.
Reuse verified baseline archives by exact name, version and checksum.
Include package license and advisory evidence, with explicit distinctions
among build, test and runtime graphs.

Once the three candidate locks have been resolved and reviewed, the
existing preparation tool can acquire their archive union in one pass.
Run the download step only on an authorized acquisition runner, using
the baseline lock only if its corresponding archive set is verified and
available for the subsequent vendor step.

```sh
python3 -B m5/containment-ci/development/prepare-crates.py download \
  root-candidate.lock supplemental-crates --base-lock verified-base.lock \
  --include-lock neo4j-trial.lock --include-lock postgres-trial.lock

python3 -B m5/containment-ci/development/prepare-crates.py vendor \
  root-candidate.lock supplemental-crates --supplement verified-base-crates \
  --include-lock neo4j-trial.lock --include-lock postgres-trial.lock \
  --vendor-dir reviewed-vendor
```

Run offline locked compilation and targeted adapter and browser tests
after acquisition. Keep the driver's candidate archives separate from
root admission decisions. The serde_json change affects the D-049 lock
fingerprint and each of the four reviewed shim graph fingerprints.
Generate those exact inputs for review and preserve the enforced
fingerprints, exception scope, expiry, and release refusal until the
required disposition is recorded. Rerun live OSV against the exact
candidate before reporting a clean dependency gate.
[Decision log](DECISION-LOG.md)
