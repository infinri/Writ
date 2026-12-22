# Workspace URL security update

RustSec advisory RUSTSEC-2026-0592 (GHSA-hrj5-67jp-wqp9) identifies a
denial of service in URL origin handling through 2.5.8 and lists 2.5.9 as
the first patched release. This was verified in RustSec's advisory
database at `8b46c1ad6c00f8bf237b4b12a64652364eb3b2e8`. The upstream
`v2.5.9` tag resolves to `ad1c66cbff6e318393d872641e30589ff9687b9c`
and its manifest requires `form_urlencoded ^1.2.3`,
`percent-encoding ^2.3.2`, and `idna ^1.1.0`.
[Advisory record](https://github.com/RustSec/advisory-db/blob/8b46c1ad6c00f8bf237b4b12a64652364eb3b2e8/crates/url/RUSTSEC-2026-0592.md)
· [Upstream manifest](https://github.com/servo/rust-url/blob/ad1c66cbff6e318393d872641e30589ff9687b9c/url/Cargo.toml)

At `aee5523`, the root lock has `url 2.5.8` and
`form_urlencoded 1.2.2`. The direct parents of `url` are the four
WebAuthn 0.6.2 crates `webauthn-rs`, `webauthn-rs-core`,
`webauthn-rs-proto`, and the test-only `webauthn-authenticator-rs`.
The production path starts at `writ-service` and
`writ-approval-server`, both through `writ-approval → webauthn-rs`.
The dev path starts at `writ-approval → webauthn-authenticator-rs`.
The other five tracked locks contain no `url` entry.

Expect two version and checksum replacements in the root lock
(`url 2.5.9` and `form_urlencoded 1.2.3`). The existing `idna 1.1.0`
and `percent-encoding 2.3.2` satisfy the upstream requirements.
Check the published manifest and the actual resolver diff before accepting
this candidate. The upstream tag confirms the proposed dependencies.
The official registry supplies the checksums and the exact package bytes.

## Owner acquisition

Reuse the authorized temporary acquisition environment from the
[consolidated handoff](OWNER-DEPENDENCY-HANDOFF.md), with its existing
pinned Cargo on PATH and official crates.io source enabled. Use a clean
detached checkout of the reviewed checkpoint `aee5523` and a private
output directory. The sandbox returned explicit local policy denials for
`index.crates.io`, `static.crates.io`, and `crates.io`.

```sh
set -eu
umask 077
base=aee55237aa0c202344d7bd9c069e7ea538ec0d56
test "$(git rev-parse HEAD)" = "$base"
test -z "$(git status --porcelain)"
out=$(mktemp -d)
printf '%s\n' "$base" > "$out/source-id"
git show "$base:Cargo.lock" > "$out/base-Cargo.lock"
for path in 3/u/url fo/rm/form_urlencoded; do
  curl --fail --silent --show-error --proto '=https' \
    "https://index.crates.io/$path" -o "$out/${path##*/}.index"
done
cargo update --config registries.crates-io.protocol='"sparse"' -p url --precise 2.5.9
cargo update --config registries.crates-io.protocol='"sparse"' -p form_urlencoded --precise 1.2.3
git diff -- Cargo.lock
cp Cargo.lock "$out/Cargo.lock"
python3 - "$out" <<'PY'
import json
from pathlib import Path
import sys
import tomllib

root = Path(sys.argv[1])
base = tomllib.loads((root / "base-Cargo.lock").read_text())
candidate = tomllib.loads((root / "Cargo.lock").read_text())
expected_versions = {"url": "2.5.9", "form_urlencoded": "1.2.3"}
for name, version in expected_versions.items():
    records = (json.loads(line) for line in (root / f"{name}.index").read_text().splitlines())
    matching = [entry for entry in records if entry["name"] == name and entry["vers"] == version]
    if len(matching) != 1 or matching[0]["yanked"]:
        raise SystemExit(f"{name} {version}: missing or yanked registry release")
    locked = [pkg for pkg in base["package"] if pkg["name"] == name]
    if len(locked) != 1:
        raise SystemExit(f"{name}: expected one base package")
    locked[0].update(version=version, checksum=matching[0]["cksum"])
if candidate != base:
    raise SystemExit("Candidate differs from the two expected registry updates")
PY
python3 m5/containment-ci/development/prepare-crates.py download \
  "$out/Cargo.lock" "$out/crates" --base-lock "$out/base-Cargo.lock"
tar -C "$out" -cf "$out.tar" source-id Cargo.lock url.index form_urlencoded.index crates
sha256sum "$out.tar"
```

The check requires an unyanked sparse-index entry with the matching
`cksum` for each package. Review the lock diff before transfer. If the
resolver produces a wider change, review that change before acquiring
a replacement candidate. Send the small archive through the existing
authenticated owner handoff and record its SHA-256 independently.
Reuse the toolchain, SQLite inputs, and unchanged registry archives
already present in the sandbox.

## Candidate review and CI

- Verify the handoff digest, base source ID, index records, published
  manifests, and both archive hashes. Resolve the candidate against
  the verified workspace archives plus these two supplements. For
  `prepare-crates.py vendor`, keep the verified base archive directory
  and supply one fresh `--supplement` directory containing the prior
  workspace supplement and the two verified new archives.
- Review standalone, combined runtime, and combined test dependency
  closures, features, licences, release dates and live OSV. Update the
  exact entries for both packages in `approval/deps-allowlist.json`,
  preserving its accumulated decisions. The original generator predates
  the current allow-list configuration.
- Record the D-049 fingerprint delta using
  `kernel/tools/check_deps.py` and seek disposition for the exact
  candidate before replacing the reviewed fingerprints. The previous
  lock-only disposition covered one internal edge. The root lock and the
  combined review graphs must be checked for this change. Keep the
  D-047, D-049, D-050 and D-051 enforcement in force. Retain the
  M6 Ed25519 3.0.0 and Curve25519 5.1.0 locks and review evidence.
- Run the locked workspace format, lint, build and test gates. Verify
  passkey registration and authentication, synchronized passkeys and
  origin/RP-ID rejection through `writ-approval` tests. Run the
  approval listener tests and existing approval browser suite for the
  localhost ceremony, session and origin checks. Run the service and
  MCP regressions including the standalone MCP dependency scope, then
  verify the SBOM and live advisory gate on the final CI commit.
