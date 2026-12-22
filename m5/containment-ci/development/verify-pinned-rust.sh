#!/bin/bash
# Run the offline Rust gates on the sandbox overlay or a verified disposable-guest source.
set -euo pipefail
usage() {
  printf 'usage: %s OWNER_SOURCE_BUNDLE AUTHENTICATED_RUST_PREFIX DEPENDENCY_CACHE\n' "$0" >&2
  printf '       %s --guest-source SOURCE_TAR EXPECTED_COMMIT EXPECTED_SHA256 AUTHENTICATED_RUST_PREFIX DEPENDENCY_CACHE WORK_PARENT\n' "$0" >&2
  exit 2
}
dev=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
umask 077
guest=false
if [[ "${1:-}" == --guest-source ]]; then
  test "$#" -eq 7 || usage
  guest=true
  archive=$(realpath -e "$2")
  commit=$3 checksum=$4
  rust=$(realpath -e "$5")
  dependencies=$(realpath -e "$6")
  parent=$(realpath -e "$7")
  test "$(id -u)" -ne 0
  test "$(uname -m)" = x86_64
  if ! command -v systemd-detect-virt >/dev/null || ! systemd-detect-virt --vm --quiet; then
    echo "run from a disposable VM" >&2
    exit 2
  fi
  if systemd-detect-virt --container --quiet; then
    echo "run from the disposable VM, outside containers" >&2
    exit 2
  fi
  . /etc/os-release
  test "$ID" = ubuntu && test "$VERSION_ID" = 24.04
  test "$(ls -1 /sys/class/net)" = lo
  test -f /etc/writ-disposable-vm && test ! -L /etc/writ-disposable-vm
  test "$(stat -c '%u:%a' /etc/writ-disposable-vm)" = 0:644
  test "$(cat /etc/writ-disposable-vm)" = "$(printf '%s\n' writ-disposable-vm/1 name=writ-m5a12-qualification)"
  test ! -e /etc/writ/reference-image && test ! -e /var/lib/writ-ci/result.json
  [[ $commit =~ ^[a-f0-9]{40}$ && $checksum =~ ^[a-f0-9]{64}$ ]]
  printf '%s  %s\n' "$checksum" "$archive" | sha256sum -c --strict
  test "$(git get-tar-commit-id < "$archive")" = "$commit"
  work=$(mktemp -d "$parent/r.XXXXXX")
  # Linux pathname Unix sockets have a 108-byte address field. Leave room for test suffixes.
  test "$(printf '%s' "$work" | wc -c)" -le 38 || { echo "use a shorter guest work parent" >&2; exit 2; }
  mkdir "$work/tmp" "$work/run"
  export TMPDIR="$work/tmp" XDG_RUNTIME_DIR="$work/run" GIT_CEILING_DIRECTORIES="$work"
  printf 'verified guest source commit: %s\nsource tar SHA-256: %s\n' "$commit" "$checksum" > "$work/source-id"
else
  test "$#" -eq 3 || usage
  candidate=$(CDPATH= cd -- "$dev/../../.." && pwd)
  owner_bundle=$(realpath -e "$1")
  rust=$(realpath -e "$2")
  dependencies=$(realpath -e "$3")
  work=$(mktemp -d /tmp/m5a12-rust-verify.XXXXXX)
fi
printf 'Rust work directory: %s\n' "$work"
if $guest; then
  seal_outputs() {
    local status=$?
    trap - EXIT
    (cd "$work" && find . -maxdepth 1 -type f \( -name '*.log' -o -name '*.json' -o -name gates.tsv -o -name source-id \) -print0 |
      sort -z | xargs -0 sha256sum > SHA256SUMS) || status=1
    printf 'Rust verification and regression outputs: %s\n' "$work"
    exit "$status"
  }
  trap seal_outputs EXIT
fi
source="$work/base"
mkdir "$source"
export PATH="$rust/bin:$PATH"
rustc --version | grep -E '^rustc 1\.99\.1 '
cargo --version | grep -E '^cargo 1\.99\.1 '
for tool in cc ar pkg-config; do
  command -v "$tool" >/dev/null || { echo "missing native build prerequisite: $tool" >&2; exit 2; }
done
test -s "$dependencies/sqlite-amalgamation-3540100.zip"
if $guest; then
  tar -xf "$archive" -C "$source" --no-same-owner
  verified_dev="$source/m5/containment-ci/development"
  for helper in verify-pinned-rust.sh guest-regression-preflight.py prepare-crates.py; do
    cmp "$dev/$helper" "$verified_dev/$helper"
  done
  dev="$verified_dev"
  python3 "$dev/guest-regression-preflight.py" "$work" 2>&1 | tee "$work/preflight.log"
else
  base=f3e17050858ceab69ac50559e536abec00b3c5d1
  git init -q "$source"
  git -C "$source" bundle verify "$owner_bundle"
  git -C "$source" fetch -q "$owner_bundle" HEAD
  test "$(git -C "$source" rev-parse FETCH_HEAD)" = "$base"
  git -C "$source" archive "$base" | tar -xf - -C "$source"
  for path in Cargo.lock broker/src/contracts.rs broker/src/execute.rs broker/src/store.rs \
    broker/src/workflow.rs containment/src/bwrap.rs containment/src/gate.rs \
    kernel/src/contracts.rs kernel/src/ids.rs \
    persistence/sqlite/src/workflow.rs persistence/sqlite/src/runner_tests.rs \
    service/Cargo.toml service/deps-allowlist.json service/src/config.rs service/src/lib.rs \
    service/src/launcher_runner.rs service/src/runner_daemon.rs service/src/runner_inputs.rs; do
    install -m 0644 "$candidate/$path" "$source/$path"
  done
  for path in containment/src/launcher.rs service/src/main.rs service/src/runner_provision.rs; do
    if [[ -f "$candidate/$path" ]]; then
      install -m 0644 "$candidate/$path" "$source/$path"
    fi
  done
fi
vendor="$work/vendor"
python3 "$dev/prepare-crates.py" vendor \
  "$source/Cargo.lock" "$dependencies/crates" --vendor-dir "$vendor"
mkdir "$work/sqlite-cache"
install -m 0644 "$dependencies/sqlite-amalgamation-3540100.zip" "$work/sqlite-cache/"
WRIT_M1_TOOLCHAINS="$work/native" "$source/m1/tools/install-sqlite.sh" "$work/sqlite-cache"
sqlite="$work/native/sqlite-3.54.1-r2"
export SQLITE3_INCLUDE_DIR="$sqlite/include" SQLITE3_LIB_DIR="$sqlite/lib" SQLITE3_STATIC=1
export PKG_CONFIG_LIBDIR="$sqlite/lib/pkgconfig"
export CARGO_HOME="$work/cargo-home"
export CARGO_TARGET_DIR="$work/target"
export CARGO_NET_OFFLINE=true
mkdir "$CARGO_HOME"
python3 - "$vendor" "$CARGO_HOME/config.toml" <<'PY'
import json, pathlib, sys
vendor, config = sys.argv[1:]
pathlib.Path(config).write_text(
    '[source.crates-io]\nreplace-with = "pinned-vendor"\n'
    '[source.pinned-vendor]\ndirectory = ' + json.dumps(vendor) + '\n')
PY
cd "$source"
failed=0
run_gate() {
  local name=$1
  shift
  if "$@" 2>&1 | tee "$work/$name.log"; then
    printf '%s\tPASS\n' "$name" >> "$work/gates.tsv"
    return 0
  else
    printf '%s\tFAIL\n' "$name" >> "$work/gates.tsv"
    failed=1
    return 1
  fi
}
check_passed_tests() {
  local name=$1 expected=$2
  if ! awk -v count="$expected" '
    /^test result: ok[.] / {
      if (index($0, "test result: ok. " count " passed; 0 failed; 0 ignored;") == 1) found=1
    }
    END { exit !found }' "$work/$name.log"; then
    printf '%s: expected exactly %s successful test(s)\n' "$name" "$expected"
    return 1
  fi
}
run_required_tests() {
  local name=$1 expected=$2
  shift 2
  if run_gate "$name" "$@"; then
    run_gate "$name-count" check_passed_tests "$name" "$expected"
  fi
}
run_gate format cargo fmt --all --check || true
run_gate lint cargo clippy --workspace --all-targets --locked --offline -- -D warnings || true
run_gate build cargo build --workspace --locked --offline || true
run_gate launcher-build cargo build --locked --offline --profile launcher -p writ-containment || true
clean_fds=m3/tools/run-with-clean-fds.sh
run_gate workspace-tests "$clean_fds" cargo test --workspace --locked --offline --no-fail-fast || true
run_required_tests sqlite-crash 5 "$clean_fds" cargo test -p writ-ledger-sqlite --locked --offline --lib kill_tests -- --ignored --test-threads=1 || true
run_required_tests fs-crash 5 "$clean_fds" cargo test -p writ-fs-effects --locked --offline --lib kill_tests -- --ignored --test-threads=1 || true
run_required_tests fs-property 1 "$clean_fds" cargo test -p writ-fs-effects --locked --offline --lib prop_tests::sigkill_property -- --ignored --test-threads=1 || true
run_required_tests started-run 1 "$clean_fds" cargo test -p writ-ledger-sqlite --locked --offline --lib kill_tests::sigkill_during_a_runner_job_leaves_the_run_started_and_never_reruns -- --ignored --exact --test-threads=1 || true
run_required_tests descriptor-limit 1 "$clean_fds" cargo test -p writ-containment --locked --offline --lib source::tests::copy_of_a_wide_tree_holds_few_descriptors -- --exact --test-threads=1 || true
run_required_tests provision-authority 1 "$clean_fds" cargo test -p writ-service --locked --offline --lib runner_provision::tests::provisioning_authority_is_bound_to_the_manifest_scope_and_operations -- --exact || true
run_required_tests provision-manifest 1 "$clean_fds" cargo test -p writ-service --locked --offline --lib runner_provision::tests::revision_zero_manifest_requires_all_eight_fields -- --exact || true
run_gate closure-unit python3 -m unittest discover -s m3/closure || true
if run_gate adapter-build cargo build --release --locked --offline -p writ-ledger-sqlite --example m3_line_adapter; then
  adapter=$CARGO_TARGET_DIR/release/examples/m3_line_adapter
  run_gate broker-properties "$clean_fds" python3 m3/props/run.py --profile ci --proto "$adapter" --out "$work/m3-props.json" || true
  if run_gate closure python3 m3/closure/check.py --proto "$adapter" --repeat 2 --report "$work/m3-08-closure.json"; then
    run_gate closure-report python3 m3/closure/check.py --proto "$adapter" --verify-report "$work/m3-08-closure.json" || true
  else
    printf 'closure-report\tSKIP\n' >> "$work/gates.tsv"
  fi
else
  printf 'broker-properties\tSKIP\nclosure\tSKIP\nclosure-report\tSKIP\n' >> "$work/gates.tsv"
fi
if run_gate parity-build cargo build --release --locked --offline --example m1_line_adapter; then
  run_gate parity python3 m1/driver/parity.py --proto "$CARGO_TARGET_DIR/release/examples/m1_line_adapter" \
    --manifest m1/fixtures/manifest.json --repeat 2 --out "$work/parity.json" \
    --sets canonical-vector,strict-json,golden-decisions,transition-decisions,acceptance-binding,external-refusal,protocol-decide,protocol-acceptance || true
else
  printf 'parity\tSKIP\n' >> "$work/gates.tsv"
fi
cat "$work/gates.tsv"
if ! $guest; then
  printf 'Rust verification and regression outputs: %s\n' "$work"
fi
exit "$failed"
