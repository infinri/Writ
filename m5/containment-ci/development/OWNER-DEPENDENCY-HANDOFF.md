# Consolidated Writ dependency handoff

Use the authorized dependency acquisition environment and the existing owner
transfer. Start with a detached, clean checkout of reviewed integration
commit `91173a618eccaeddfaee526d9462b3d08a122dba`. Resolve wheels in a Linux
environment matching the receiving Python ABI and architecture. Record the
exact reviewed Tantivy version for the V1 baseline before resolving that wheel
closure. The retained V1 environment freeze records `tantivy==0.27.0`.
Use the baseline review to confirm that pin for the receiving platform.
The current sandbox policy denies crates.io and PyPI requests.
[Recorded V1 environment](../../../docs/audit/m0/live-host/2026-11-06-sandbox-readiness/evidence/writ-v1-freeze.txt)

## Acquire and seal

From a clean continuation checkout containing the executable acquisition
helper, run this in the authorized Linux x86_64 CPython 3.14 acquisition
environment after confirming the V1 pin. The helper binds the baseline
inputs to `91173a6`, uses the official registry and PyPI, and includes the
separate Dalek candidate bundle when locked sourcing succeeds. An unavailable
candidate is recorded in `dalek-status`.

```sh
transfer=$(mktemp -d)
bash m5/containment-ci/development/acquire-owner-inputs.sh "$transfer/writ-m5-inputs.tar"
```

Copy the archive through the same authenticated owner handoff used for
the base transfer. Send the SHA-256 through the authenticated transfer
record independently of the archive.

Use the verified Rust/SQLite base already supplied. This transfer carries
only the supplemental registry inputs, both Python closures, and the optional
coordinated candidate. Acquire published archives from the official
registries using the reviewed helpers. The Cargo helper checks each archive
against the exact lock. The wheel helper checks the official PyPI artifact
origin and pins each wheel to its reported SHA-256.

```sh
set -eu
cd "${WRIT_REVIEWED:?set to the reviewed detached checkout}"
source_id=91173a618eccaeddfaee526d9462b3d08a122dba
test "$(git rev-parse HEAD)" = "$source_id"
test -z "$(git status --porcelain)"
umask 077
inputs=$(mktemp -d)
dev=m5/containment-ci/development
printf '%s\n' "$source_id" > "$inputs/source-id"
python3 -VV > "$inputs/python-platform"
python3 -c 'import sysconfig; print(sysconfig.get_platform()); print(sysconfig.get_config_var("SOABI"))' >> "$inputs/python-platform"
git show f3e17050858ceab69ac50559e536abec00b3c5d1:Cargo.lock > "$inputs/base-Cargo.lock"

acquire_lock() {
  cp "$1" "$inputs/$2-Cargo.lock"
  python3 "$dev/prepare-crates.py" download "$inputs/$2-Cargo.lock" \
    "$inputs/$2-crates" --base-lock "$inputs/base-Cargo.lock"
}
acquire_lock Cargo.lock workspace
acquire_lock m6/publication/Cargo.lock publication
acquire_lock m6/management/Cargo.lock management

acquire_wheels() {
  label=$1
  requirement=$2
  python3 -m pip --isolated install --dry-run --ignore-installed --only-binary=:all: \
    --index-url https://pypi.org/simple --report "$inputs/$label-report.json" "$requirement"
  python3 "$dev/prepare-wheel-lock.py" "$inputs/$label-report.json" \
    "$inputs/$label-wheel-lock.txt" --require "$requirement"
  python3 -m pip --isolated download --no-deps --only-binary=:all: --require-hashes \
    --index-url https://pypi.org/simple -r "$inputs/$label-wheel-lock.txt" \
    --dest "$inputs/$label-wheels"
}
test "$(cat requirements-v2-docs.txt)" = jsonschema==4.23.0
acquire_wheels schema jsonschema==4.23.0
acquire_wheels tantivy "tantivy==${WRIT_TANTIVY_VERSION:?set to the reviewed version}"
```

Use a separate evaluation worktree for the
[coordinated Dalek candidate](../../../m6/publication/DEPENDENCIES.md#candidate-sourcing-and-replay).
Confirm an unyanked stable registry release of `curve25519-dalek` at or above
`5.1.0` within major 5, compatible with Ed25519 3.0.0. If available, record the
authenticated registry records, resolve both candidate locks with the same
reviewed releases and commit the manifests and locks on the candidate branch.
From the acquisition shell:

```sh
if [ -n "${WRIT_DALEK_CANDIDATE:-}" ]; then
  test -z "$(git -C "$WRIT_DALEK_CANDIDATE" status --porcelain)"
  candidate_id=$(git -C "$WRIT_DALEK_CANDIDATE" rev-parse HEAD)
  git -C "$WRIT_DALEK_CANDIDATE" merge-base --is-ancestor "$source_id" "$candidate_id"
  printf '%s\n' "$candidate_id" > "$inputs/dalek-source-id"
  git -C "$WRIT_DALEK_CANDIDATE" bundle create "$inputs/dalek-candidate.bundle" \
    HEAD "^$source_id"
  acquire_lock "$WRIT_DALEK_CANDIDATE/m6/publication/Cargo.lock" dalek-publication
  acquire_lock "$WRIT_DALEK_CANDIDATE/m6/management/Cargo.lock" dalek-management
fi
tar -C "$inputs" -cf "$inputs.tar" .
sha256sum "$inputs.tar"
```

Include the registry records and release review with the transfer record.
Verify the candidate bundle against the reviewed base before importing its
HEAD to a separate evaluation ref. Verify that it equals the recorded ID.
If there is no suitable published release, record the registry result and
transfer the baseline materials so conventional verification can proceed.
Record the archive digest through the authenticated handoff separately from
the archive bytes.

## Verify and replay

Verify the archive SHA-256 against the authenticated transfer record before
extracting into a fresh private directory. Compare the source ID and three
baseline locks to the reviewed checkout. Check the Python ABI and architecture,
then regenerate both wheel locks from the transferred reports with the reviewed
helper and compare the results byte-for-byte. In separate fresh virtual
environments install each closure using `pip --isolated install --no-index
--only-binary=:all: --require-hashes --find-links WHEEL_DIR -r WHEEL_LOCK`.
Run the HostAdapter schema tests and the same-input V1 retrieval comparison
with their respective environments.

For each root, publication and management lock, create a fresh vendor
directory using the original base archives and its corresponding supplement.
The base archive directory must be the verified owner transfer used for
`f3e1705`.

```sh
cmp Cargo.lock "$inputs/workspace-Cargo.lock"
cmp m6/publication/Cargo.lock "$inputs/publication-Cargo.lock"
cmp m6/management/Cargo.lock "$inputs/management-Cargo.lock"
for label in workspace publication management; do
  python3 m5/containment-ci/development/prepare-crates.py vendor \
    "$inputs/$label-Cargo.lock" "$base_crates" \
    --supplement "$inputs/$label-crates" --vendor-dir "$scratch/$label-vendor"
done
```

Use separate Cargo homes with their respective vendor source replacements.
Follow the [pinned validation procedure](RUST-VALIDATION.md) and retain
results from the full applicable verification. Check the proposed Dalek
source separately. Compare its two locks byte-for-byte with the transferred
locks, repeat the archive verification, and run its coordinated graph,
license, SBOM, advisory and behavioral review. Keep RUSTSEC-2026-0620 open
until the candidate clears verification. The narrow D-049 lock fingerprint
replacement is recorded in the [decision log](../../../docs/implementation/DECISION-LOG.md).
