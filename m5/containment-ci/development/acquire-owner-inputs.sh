#!/usr/bin/env bash
# Run in the authorized acquisition environment from the integrated Writ checkout.
set -euo pipefail
umask 077

if [[ $# != 1 ]]; then
  echo "Usage: $0 /absolute/path/to/new-writ-inputs.tar" >&2
  exit 2
fi
archive=$1
[[ $archive = /* && ! -e $archive && ! -e $archive.sha256 ]]
review=91173a618eccaeddfaee526d9462b3d08a122dba
cd "$(git rev-parse --show-toplevel)"
[[ -z $(git status --porcelain) ]]
git merge-base --is-ancestor "$review" HEAD
root=$PWD
dev=$root/m5/containment-ci/development
scratch=$(mktemp -d)
inputs=$scratch/inputs
candidate=$scratch/candidate
mkdir "$inputs"
cleanup() {
  if [[ -e $candidate/.git ]]; then
    git -C "$root" worktree remove --force "$candidate" || return
  fi
  rm -rf "$scratch"
}
trap cleanup EXIT

python3 - <<'PYABI'
import sysconfig

assert sysconfig.get_platform() == "linux-x86_64", "use the receiving Linux x86_64 platform"
assert sysconfig.get_config_var("SOABI") == "cpython-314-x86_64-linux-gnu", "use the receiving CPython 3.14 ABI"
PYABI
printf '%s\n' "$review" > "$inputs/source-id"
python3 -VV > "$inputs/python-platform"
python3 -c 'import sysconfig; print(sysconfig.get_platform()); print(sysconfig.get_config_var("SOABI"))' >> "$inputs/python-platform"
git show f3e17050858ceab69ac50559e536abec00b3c5d1:Cargo.lock > "$inputs/base-Cargo.lock"

acquire_lock() {
  git show "$1:$2" > "$inputs/$3-Cargo.lock"
  python3 "$dev/prepare-crates.py" download "$inputs/$3-Cargo.lock" \
    "$inputs/$3-crates" --base-lock "$inputs/base-Cargo.lock"
}
acquire_lock "$review" Cargo.lock workspace
acquire_lock "$review" m6/publication/Cargo.lock publication
acquire_lock "$review" m6/management/Cargo.lock management

acquire_wheels() {
  local label=$1 requirement=$2
  python3 -m pip --isolated install --dry-run --ignore-installed --only-binary=:all: \
    --index-url https://pypi.org/simple --report "$inputs/$label-report.json" "$requirement"
  python3 "$dev/prepare-wheel-lock.py" "$inputs/$label-report.json" \
    "$inputs/$label-wheel-lock.txt" --require "$requirement"
  python3 -m pip --isolated download --no-deps --only-binary=:all: --require-hashes \
    --index-url https://pypi.org/simple -r "$inputs/$label-wheel-lock.txt" \
    --dest "$inputs/$label-wheels"
}
test "$(git show "$review:requirements-v2-docs.txt")" = jsonschema==4.23.0
acquire_wheels schema jsonschema==4.23.0
acquire_wheels tantivy tantivy==0.27.0

acquire_dalek() {
  local version label manifest
  curl -fsS https://index.crates.io/cu/rv/curve25519-dalek > "$inputs/curve25519-dalek.index"
  curl -fsS https://index.crates.io/ed/25/ed25519-dalek > "$inputs/ed25519-dalek.index"
  version=$(python3 - "$inputs" <<'PY'
import json
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
def available(name):
    for line in (root / f"{name}.index").read_text().splitlines():
        row = json.loads(line)
        if row["name"] != name:
            raise ValueError(f"unexpected package in {name} registry record")
        if not row["yanked"] and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", row["vers"]):
            yield tuple(map(int, row["vers"].split(".")))

curves = sorted(v for v in available("curve25519-dalek") if (5, 1, 0) <= v < (6, 0, 0))
if (3, 0, 0) in available("ed25519-dalek") and curves:
    print(".".join(map(str, curves[0])))
PY
)
  if [[ -z $version ]]; then
    printf '%s\n' 'No eligible stable unyanked registry pair found.' > "$inputs/dalek-status"
    return
  fi
  [[ $(cargo --version) == "cargo 1.99.1 "* ]]
  git worktree add --detach "$candidate" "$review"
  python3 - "$candidate" <<'PY'
from pathlib import Path
import sys

for label in ("publication", "management"):
    manifest = Path(sys.argv[1]) / "m6" / label / "Cargo.toml"
    text = manifest.read_text()
    old = 'ed25519-dalek = { version = "=2.2.0",'
    assert text.count(old) == 1
    manifest.write_text(text.replace(old, 'ed25519-dalek = { version = "=3.0.0",'))
PY
  for label in publication management; do
    manifest="$candidate/m6/$label/Cargo.toml"
    cargo update --manifest-path "$manifest" --package ed25519-dalek --precise 3.0.0
    cargo update --manifest-path "$manifest" --package curve25519-dalek --precise "$version"
  done
  python3 - "$candidate" "$inputs" "$version" <<'PYCHECK'
import json
import sys
import tomllib
from pathlib import Path

candidate, records = map(Path, sys.argv[1:3])
for label in ("publication", "management"):
    lock = tomllib.loads((candidate / "m6" / label / "Cargo.lock").read_text())["package"]
    for name, version in (("curve25519-dalek", sys.argv[3]), ("ed25519-dalek", "3.0.0")):
        entries = [row for row in lock if row["name"] == name]
        assert len(entries) == 1
        entry = entries[0]
        row = next(item for line in (records / f"{name}.index").read_text().splitlines()
                   if (item := json.loads(line))["vers"] == version)
        assert entry["version"] == version and entry["checksum"] == row["cksum"]
        assert entry["source"] == "registry+https://github.com/rust-lang/crates.io-index"
PYCHECK
  git -C "$candidate" add m6/{publication,management}/{Cargo.toml,Cargo.lock}
  git -C "$candidate" commit -m "Evaluate Ed25519 3.0.0 with curve25519-dalek $version"
  local tip
  tip=$(git -C "$candidate" rev-parse HEAD)
  printf '%s\n' "$tip" > "$inputs/dalek-source-id"
  git -C "$candidate" bundle create "$inputs/dalek-candidate.bundle" HEAD "^$review"
  for label in publication management; do
    git -C "$candidate" show "HEAD:m6/$label/Cargo.lock" > "$inputs/dalek-$label-Cargo.lock"
    python3 "$dev/prepare-crates.py" download "$inputs/dalek-$label-Cargo.lock" \
      "$inputs/dalek-$label-crates" --base-lock "$inputs/base-Cargo.lock"
  done
}

# Retain the baseline transfer even if candidate sourcing is unavailable.
set +e
(set -e; acquire_dalek)
status=$?
set -e
if [[ $status != 0 ]]; then
  rm -rf "$inputs"/dalek-*
  printf 'Candidate acquisition failed with exit %s.\n' "$status" > "$inputs/dalek-status"
fi
tar -C "$inputs" -cf "$archive" .
(cd "$(dirname "$archive")" && sha256sum "$(basename "$archive")") | tee "$archive.sha256"
