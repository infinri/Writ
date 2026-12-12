# Consolidated Rust registry acquisition

## December 12 bounded review at 946dc90

The development and release gates ran against the D-064 lock
`3acfcb83a49132b4a7bf4ef90e04e543abf6cfd7b6cb2cbb739d0d89591cddd7`
with Cargo and Rust 1.99.1. OSV returned a new finding for the built WebAuthn
dependency `crypto-glue 0.2.3 → p521 0.14.0`. Development refused
RUSTSEC-2026-0662. Release refused that finding and RUSTSEC-2026-0543
on locked, unbuilt Chrono 0.4.45. Neither RSA finding returned. The new
advisory was published December 9 and identifies 0.14.1 as fixed. Its
package-level OSV query returned zero findings. The upstream glue manifest
requires p521 0.14 unconditionally. The verified registry index stops at
0.14.0 and the canonical patch archive is absent. The Debian 0.13.3 source
falls outside the declared range. [p521 advisory](https://api.osv.dev/v1/vulns/RUSTSEC-2026-0662)

The live Chrono advisory covers all releases with no fixed event. Both
retained candidate manifests verified against their checksum lists, and
the authenticated combined lock matched the root lock. The ten existing
compatible serde_with resolutions through 3.25.0 retain Chrono under
WebAuthn 0.6.2. The optional lock edge persists with Chrono build features
disabled. There is no new authenticated WebAuthn resolution. The local
network rules denied the official Rust sparse index, canonical p521 archive,
Python package index and GitHub releases API. D-048's locked-only refusal
and D-049's original December 18 00:00 UTC deadline retain their scopes.
[Chrono advisory](https://api.osv.dev/v1/vulns/RUSTSEC-2026-0543)

### One authenticated acquisition handoff

Use the existing authorized acquisition runner and independently retained
manifest digest and runner identity. Return one bundle covering these inputs.

- From the exact branch lock, use Cargo 1.99.1 and
  `cargo update -p p521 --precise 0.14.1`. Include the resulting lock,
  official sparse records, verified canonical archives for its delta, and
  the four target/feature graph inputs used in D-064. This trial can proceed
  independently of a Chrono solution.
- Supply current official sparse records for the approved WebAuthn family
  (webauthn-rs, webauthn-rs-core, webauthn-rs-proto, webauthn-attestation-ca),
  serde_with and chrono. If a newer compatible selection actually removes
  the finding, include its trial lock, changed canonical archives and
  resolved graphs. An unchanged inventory needs only dated index evidence.
- For the existing public PKCE adapter, obtain a maintained Authlib-compatible
  runtime for the installed Linux targets, including the exact interpreter
  and cryptography/native library closure. Return exact package identities,
  official distribution metadata, canonical artifacts and hashes, licenses,
  source/build provenance and current full-closure advisory results.
  Record any remaining blockers if the runner cannot resolve a clear set.

The development lock may change after the applicable source, graph,
age, compatibility and security reviews and targeted WebAuthn regression
checks. Release still requires the unchanged release gate. Runtime
integration, package regressions and provider-neutral service binding remain
ordinary ENT-02 work when its inputs arrive. Issuer admission and actual
production configuration remain separate. [Identity runtime review](../../m10/oidc-review/README.md)

## Historical permanent release remediation and outstanding authenticated inputs

The live OSV recheck against the 270-package root lock at `77c2e9b`
passed the development gate and failed the release gate on Chrono
`0.4.45` (RUSTSEC-2026-0543) and RSA `0.10.0-rc.19`
(RUSTSEC-2023-0071 and GHSA-c38w-74pg-36hr). Separate package queries
returned zero findings for `crypto-glue 0.2.3`, `rsa 0.10.0` and
`rmcp 3.12.1`. These queries cover the named versions only. The existing
Neo4j and PostgreSQL locks returned zero findings across 70 and 118
registry packages respectively.

The reviewed WebAuthn 0.6.2 manifests permit `crypto-glue ^0.2.1`. Obtain
the official sparse records and canonical archives to resolve and build the
`crypto-glue 0.2.3` and stable RSA `0.10.0` combination, then repeat the
WebAuthn and approval browser suites. Trial `rmcp 3.12.1` with the
existing server and async read/write features, checking all four shim
fingerprints and transport and lifecycle behavior. The independent
Chrono path is WebAuthn's `serde_with` closure. The cached
`serde_with 3.24.0` declares optional `chrono_0_4`; removing a built
shim edge alone leaves release remediation outstanding. Require a
compatible upstream closure whose actual lock omits Chrono, then run
the unchanged full release gate. Record and review the exact resolved
security-sensitive fingerprints before admitting changes.

The official Rust sparse and archive endpoints returned explicit local-rule
denials. Gather the candidate archives and transitives together on the
authorized acquisition runner. The same offline handoff can carry the
pinned V1 MiniLM ONNX export and matching tokenizer files, exact Python
runtime and wheel or build closure for the pinned V1 pipeline (including
the actual ONNX runtime, tokenizers, Tantivy, Neo4j client and HNSW
inputs), and the pinned axe-core package with its canonical registry
integrity metadata. The npm registry also returned an explicit local-rule
denial. Include source identities, package metadata, licenses and
independently retained checksums for each group. Candidate acquisition
does not change D-049's expiry at the start of 2026-12-18 UTC.

## Historical registry remediation and adapter acquisition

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

## Authorized offline handoff procedure

The live policy recheck returned explicit local denials for both registry
hosts. The requests created no approval IDs. Leave those rules in place.
Perform the following once on an acquisition runner whose existing policy
permits the official crates.io sparse registry and archives. Use a Linux
runner, a clean directory and a preinstalled Rust and Cargo 1.99.1. Start from the exact
Writ source to be remediated. Run these commands from that checkout in Bash.

For Neo4j, acquire the Hyper 1.12.0 HTTP/1 client with Tokio 1.54.1 and
hyper-rustls 0.27.10, using the Ring provider and an explicit trust input
for qualification. The hyper-rustls manifest supports those Hyper and
Tokio versions and declares Rust 1.85 as its minimum. This graph keeps
Chrono outside the adapter. For PostgreSQL, acquire synchronous postgres
0.19.15 with postgres-native-tls 0.5.3 for the TLS trial. The connector
declares a compatible tokio-postgres range and Rust 1.85 minimum. Runtime
qualification must enforce verified peer names and review the target TLS
library and trust store. These are exact acquisition selections for
qualification. Protected deployment retains its existing review gates.
[Hyper TLS manifest](https://github.com/rustls/hyper-rustls/blob/v/0.27.10/Cargo.toml) ·
[PostgreSQL TLS manifest](https://github.com/sfackler/rust-postgres/blob/postgres-native-tls-v0.5.3/postgres-native-tls/Cargo.toml)

```bash
set -euo pipefail
cargo --version | grep -q '^cargo 1\.99\.1 '
rustc --version | grep -q '^rustc 1\.99\.1 '
writ_registry_repo=$(git rev-parse --show-toplevel)
writ_registry_work=$(mktemp -d)
writ_registry_handoff="$writ_registry_work/handoff"
writ_registry_source="$writ_registry_work/source"
mkdir -p "$writ_registry_source" "$writ_registry_handoff"/{root/approval,root/m5/mcp-shim,neo4j/src,postgres/src,index}
git -C "$writ_registry_repo" rev-parse HEAD > "$writ_registry_handoff/source-id"
git -C "$writ_registry_repo" archive HEAD | tar -x -C "$writ_registry_source"
cp "$writ_registry_source/Cargo.lock" "$writ_registry_handoff/verified-base.lock"

python3 - "$writ_registry_source" <<'PY'
from pathlib import Path
import sys

root = Path(sys.argv[1])
for name in ("approval/Cargo.toml", "m5/mcp-shim/Cargo.toml"):
    manifest = root / name
    text = manifest.read_text()
    old = 'serde_json = { version = "=1.0.154"'
    if text.count(old) != 1:
        raise SystemExit(f"unexpected serde_json pin in {name}")
    manifest.write_text(text.replace(old, 'serde_json = { version = "=1.0.157"'))
PY

cat > "$writ_registry_handoff/neo4j/Cargo.toml" <<'TOML'
[package]
name = "writ-neo4j-registry-trial"
version = "0.0.0"
edition = "2024"
publish = false

[dependencies]
hyper = { version = "=1.12.0", default-features = false, features = ["client", "http1"] }
hyper-util = { version = "=0.1.21", default-features = false, features = ["client-legacy", "http1", "tokio"] }
hyper-rustls = { version = "=0.27.10", default-features = false, features = ["http1", "ring", "tls12"] }
tokio = { version = "=1.54.1", default-features = false, features = ["net", "rt", "time"] }
TOML
cat > "$writ_registry_handoff/postgres/Cargo.toml" <<'TOML'
[package]
name = "writ-postgresql-registry-trial"
version = "0.0.0"
edition = "2024"
publish = false

[dependencies]
postgres = "=0.19.15"
postgres-native-tls = "=0.5.3"
TOML
touch "$writ_registry_handoff"/{neo4j,postgres}/src/lib.rs

export CARGO_HOME="$writ_registry_work/cargo-home"
export CARGO_REGISTRIES_CRATES_IO_PROTOCOL=sparse
cd "$writ_registry_work"
cargo update --manifest-path "$writ_registry_source/Cargo.toml" -p serde_json --precise 1.0.157
for entry in Cargo.lock approval/Cargo.toml m5/mcp-shim/Cargo.toml; do
  cp "$writ_registry_source/$entry" "$writ_registry_handoff/root/$entry"
done
for profile in neo4j postgres; do
  cargo generate-lockfile --manifest-path "$writ_registry_handoff/$profile/Cargo.toml"
done

# Use the full union unless the receiver has verified archives for the full baseline.
python3 -B "$writ_registry_source/m5/containment-ci/development/prepare-crates.py" download \
  "$writ_registry_handoff/root/Cargo.lock" "$writ_registry_handoff/crates" \
  --include-lock "$writ_registry_handoff/neo4j/Cargo.lock" \
  --include-lock "$writ_registry_handoff/postgres/Cargo.lock"

python3 - "$writ_registry_handoff" <<'PY'
import json
from pathlib import Path
import sys
import tomllib
from urllib.request import urlopen

root = Path(sys.argv[1])
registry = "registry+https://github.com/rust-lang/crates.io-index"
packages = {}
for profile in ("root", "neo4j", "postgres"):
    with (root / profile / "Cargo.lock").open("rb") as stream:
        lock = tomllib.load(stream)
    for package in lock["package"]:
        if "source" not in package:
            continue
        if package["source"] != registry:
            raise SystemExit(f"unsupported registry source: {package['name']}")
        versions = packages.setdefault(package["name"], {})
        if versions.setdefault(package["version"], package["checksum"]) != package["checksum"]:
            raise SystemExit(f"conflicting registry checksum: {package['name']} {package['version']}")

for name, versions in sorted(packages.items()):
    lower = name.lower()
    relative = (f"{len(lower)}/{lower}" if len(lower) < 3 else
                f"3/{lower[0]}/{lower}" if len(lower) == 3 else
                f"{lower[:2]}/{lower[2:4]}/{lower}")
    with urlopen(f"https://index.crates.io/{relative}", timeout=60) as response:
        raw = response.read()
    records = [json.loads(line) for line in raw.splitlines()]
    for version, checksum in versions.items():
        matches = [r for r in records if r["name"] == name and r["vers"] == version]
        if len(matches) != 1 or matches[0]["cksum"] != checksum or matches[0]["yanked"]:
            raise SystemExit(f"registry record failed verification: {name} {version}")
    destination = root / "index" / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
PY

cd "$writ_registry_handoff"
find . -type f ! -path ./SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
sha256sum SHA256SUMS
printf '%s\n' "$writ_registry_handoff"
```

Stop on a policy denial, unexpected exact pin, yanked package, conflicting
record, or checksum mismatch. Transfer the resulting directory once
through the approved authenticated channel, along with an independently
retained SHA-256 of `SHA256SUMS` and the acquisition runner identity. The
operation creates temporary source, index, and archive copies on the
acquisition runner. It makes no branch, sandbox policy, or service
changes. The compatibility check, advisory and feature review, source
integration, and D-049 disposition occur after the handoff. On receipt,
authenticate the manifest and recheck it with `sha256sum -c SHA256SUMS`
before preparing the offline vendor directory or changing the root
lockfile.

## Permanent advisory remediation candidates, December 7, 2026

The authenticated acquisition index supersedes the earlier RSA compatibility
finding. It contains non-yanked `crypto-glue 0.2.3`, which requests
`rsa ^0.10.0` with the `pkcs1v15` feature. WebAuthn 0.6.2's core and
attestation crates permit that glue version. Live OSV records RSA 0.10.0 as
the fix. Removing RSA through features is unavailable in this glue release.
Use the glue update as the first compatibility trial and retain the existing
WebAuthn ceremony and ES256 enrollment checks. The trial needs canonical
archives for at least `crypto-glue 0.2.3`, `rsa 0.10.0`, and a compatible
`crypto-bigint >=0.7.11,<0.8`, plus any further deltas from pinned resolution.
[Live RSA advisory](https://api.osv.dev/v1/vulns/RUSTSEC-2023-0071)

Live OSV still lists no fixed Chrono version. The authenticated index
contains `rmcp 3.12.0` and `3.12.1`, the first records in this bundle that
make Chrono optional and drop the unconditional `schemars/chrono04` edge.
Trial `rmcp 3.12.1` with default features disabled and the existing stdio
server features. Its new mandatory dependencies include Jiff 1.x and
Unicode general-category data. The bundle has no canonical records and
archives for the complete new closure. The Chrono package also persists
in the root lock through `serde_with` optional dependency resolution. A
pinned offline trial excluding the MCP shim confirmed that only
`serde_with 3.24.0` references Chrono in the new lock and that Chrono is
absent from the resolved all-target build tree. The index through
`serde_with 3.25.0` retains the optional Chrono declaration. The MCP
upgrade can address the built dependency, while permanent release
eligibility requires a resolution that also removes the locked Chrono.
A compatible upstream release that removes the optional lock edge is the
preferred route. Any replacement WebAuthn stack needs separate
compatibility and security review.
[Live Chrono advisory](https://api.osv.dev/v1/vulns/RUSTSEC-2026-0543)

Resolve both trials on one authorized acquisition runner against the exact
checkpoint's lock. Retain exact target and feature evidence, both generated
locks, official index records, and only the verified archive delta from the
351-input bundle. Include any Chrono-free WebAuthn closure when an upstream
compatible candidate exists. The listed packages define the initial
missing inputs. The authenticated all-target lock union determines the
complete delta. Keep the branch's reviewed lock and D-049 fingerprints in
force while the trials are evaluated. The built development exception
expires at the start of December 18, 2026 UTC.

### Reproduce the December 7 candidate resolution

The retained handoff manifest reproduced
`27c234cc800a05ba45015ea71eebe8175339c67c32b6618dc5b8084d883378e1`.
At source `36eaca1bfa843eff3dee5b27f00fc19405b091ca`, Cargo 1.99.1,
using that sparse index offline, first requested the absent `phc` record
through crypto-glue → argon2 → password-hash. The independent shim trial
first requested the absent `unicode-general-category` record. The index
contains Jiff 1.x records. Both missing records prevent Cargo from
enumerating all resolved archives in this sandbox.

On the authorized Linux acquisition runner, use the reviewed 351-archive
handoff and an exact checkout containing the acquisition script. Run with
Cargo and rustc 1.99.1 and the official crates.io sparse registry:

```sh
python3 -B scripts/acquire-advisory-trial.py /path/to/retained-handoff /path/to/new-rust-trial
```

The procedure authenticates the retained handoff, resolves the RSA trial
and the combined shim trial from the exact source, then verifies canonical
archives and creates a single delta for both locks. It writes the originating
commit, generated locks, shim manifest, required new index records, and
`archive-delta.json`. Only transfer a completed directory with its final
`SHA256SUMS`, independently retained manifest digest and runner identity.
The same command downloads axe-core 4.11.0 and verifies the tarball against
its canonical npm SHA-512 integrity record. Include the V1 model/tokenizer
and target runtime wheels with their source pins, licenses and integrity
records in the same authenticated transfer. Exact runtime and model artifact identities must
accompany those files. The V1 Python dependency ranges alone leave those
identities undetermined. Upon receipt, reproduce the graphs and four shim
fingerprints, test the WebAuthn ceremonies and transports, and run both
OSV gates. The three approved WebAuthn 0.6.2 packages using serde_with
are webauthn-attestation-ca, webauthn-rs-core and webauthn-rs-proto.

The runner also vendors the verified archive union and reproduces the
baseline, RSA-only and combined lock/feature fingerprints with network
access disabled in Cargo. Each profile in `graphs/` contains the raw
four graph inputs and their fingerprints plus the lock digest. Review the
differences before changing enforced pins. No enforcement file is updated.
