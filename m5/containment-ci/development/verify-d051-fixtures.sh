#!/usr/bin/env bash
# Run offline D-051 fixture checks with the pinned toolchain and Cargo vendor setup.
set -euo pipefail

if [[ $# != 1 ]]; then
    echo "usage: $0 OUTPUT_DIRECTORY" >&2
    exit 2
fi
mkdir -p -- "$1"
out=$(cd -- "$1" && pwd)
cd -- "$(dirname -- "$0")/../../.."

test "$(rustc --version | awk '{print $2}')" = 1.99.1
test "$(cargo --version | awk '{print $2}')" = 1.99.1
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
primary="$out/primary"
model="$out/model"
manifest=m5/model-contracts/Cargo.toml

cargo build --locked --offline --target-dir "$primary" --message-format=json-render-diagnostics \
    -p writ-kernel -p writ-broker -p writ-rpc -p writ-ledger-sqlite > "$out/build-artifacts.jsonl"
sqlite_rlib=$(python3 -c '
import json
import sys
artifacts = set()
for line in sys.stdin:
    message = json.loads(line)
    if message["reason"] == "compiler-artifact" and message["target"]["name"] == "rusqlite":
        artifacts.update(path for path in message["filenames"] if path.endswith(".rlib"))
if len(artifacts) != 1:
    sys.exit("expected exactly one rusqlite artifact from the locked build")
print(artifacts.pop())
' < "$out/build-artifacts.jsonl")
cargo fmt --manifest-path "$manifest" --all -- --check
cargo clippy --manifest-path "$manifest" --workspace --all-targets --locked --offline \
    --target-dir "$model" -- -D warnings
cargo test --manifest-path "$manifest" --workspace --locked --offline --target-dir "$model"
cargo build --manifest-path "$manifest" --workspace --locked --offline --target-dir "$model"

rust_fixture() {
    local source=$1 name=$2
    shift 2
    rustc --edition=2021 -D warnings --test "$source" \
        -L "dependency=$primary/debug/deps" \
        --extern "writ_kernel=$primary/debug/libwrit_kernel.rlib" \
        "$@" -o "$out/$name"
    "$out/$name"
}

rust_fixture m5/host-contracts/lib.rs host-contract-tests \
    --extern "writ_rpc=$primary/debug/libwrit_rpc.rlib"
rustfmt --edition 2021 --check m5/host-contracts/delegation_store_boundary.rs
rust_fixture m5/host-contracts/delegation_store_boundary.rs delegation-store-tests \
    -L "native=$SQLITE3_LIB_DIR" --extern "rusqlite=$sqlite_rlib"
rust_fixture m5/model-contracts/kernel_boundary.rs model-kernel-boundary-tests \
    -L "dependency=$model/debug/deps" \
    --extern "writ_model_contract=$model/debug/libwrit_model_contract.rlib" \
    --extern "writ_agent_runner_stub=$model/debug/libwrit_agent_runner_stub.rlib" \
    --extern "writ_model_stub_b=$model/debug/libwrit_model_stub_b.rlib"
rustfmt --edition 2021 --check m6/rule-registry/lib.rs m7/evidence-catalog/lib.rs \
    m7/retrieval-harness/lexical.rs
rust_fixture m6/rule-registry/lib.rs rule-registry-tests \
    --extern "writ_broker=$primary/debug/libwrit_broker.rlib"
rust_fixture m7/evidence-catalog/lib.rs evidence-catalog-tests

rustc --edition=2021 -D warnings -C opt-level=3 --crate-type=rlib \
    --crate-name evidence_catalog m7/evidence-catalog/lib.rs \
    -L "dependency=$primary/debug/deps" \
    --extern "writ_kernel=$primary/debug/libwrit_kernel.rlib" \
    -o "$out/libevidence_catalog.rlib"
rust_fixture m7/retrieval-harness/lexical.rs retrieval-ranker-tests \
    --extern "evidence_catalog=$out/libevidence_catalog.rlib"
rustc --edition=2021 -D warnings -C opt-level=3 m7/retrieval-harness/lexical.rs \
    -L "dependency=$primary/debug/deps" \
    --extern "writ_kernel=$primary/debug/libwrit_kernel.rlib" \
    --extern "evidence_catalog=$out/libevidence_catalog.rlib" \
    -o "$out/retrieval-lexical"

python3 -B -m unittest discover -s m5/containment-ci/development -p test_matrix_inventory.py
python3 -B -m unittest discover -s m5/containment-ci/development -p test_verify_review_inputs.py
for suite in m5/authenticator-trials m7/retrieval-harness m8 m9 m10/storage-fixtures m12/migration-fixtures; do
    python3 -B -m unittest discover -s "$suite"
done
