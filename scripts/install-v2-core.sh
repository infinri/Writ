#!/usr/bin/env bash
# Source installation for an experimental, unprivileged Linux development prefix.
set -euo pipefail
if [[ $# -lt 1 || $# -gt 2 || ( $# -eq 2 && $2 != --workshop ) ]]; then
    echo "usage: $0 NEW_PREFIX [--workshop]" >&2
    exit 2
fi
root=$(cd "$(dirname "$0")/.." && pwd)
prefix=$(realpath -m -- "$1")
if [[ -e "$prefix" || -L "$prefix" ]]; then
    echo "choose a new prefix: $prefix" >&2
    exit 1
fi
cd "$root"
target=${CARGO_TARGET_DIR:-"$root/target"}
cargo build --locked --target-dir "$target" -p writ-service --bin writ-serviced
cargo build --locked --target-dir "$target" --manifest-path m9/management/Cargo.toml --bin writ-manage-local
if [[ $# -eq 2 ]]; then
    cargo build --locked --target-dir "$target" --manifest-path m6/management/Cargo.toml --features fixtures --bins
    cargo build --locked --target-dir "$target" --manifest-path m11/Cargo.toml
fi
mkdir -p -- "$(dirname "$prefix")"
stage=$(mktemp -d -- "$(dirname "$prefix")/.writ-core.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
install -d "$stage/bin"
install "$target/debug/writ-serviced" "$target/debug/writ-manage-local" "$stage/bin/"
if [[ $# -eq 2 ]]; then
    lab="$stage/libexec/writ-core-workshop"
    install -d "$lab/bin" "$stage/share/writ-core/examples"
    for tool in writ-pack-workshop-owner writ-manage-fixture writ-pack-authority-fixture writ-contract-authority-fixture; do
        install "$target/debug/$tool" "$lab/bin/"
    done
    install m11/workshop.py "$stage/bin/writ-pack-workshop"
    cp -R m11/examples/catalog "$stage/share/writ-core/examples/"
fi
mv -nT -- "$stage" "$prefix"
[[ ! -d "$stage" ]] || { echo "prefix already exists" >&2; exit 1; }
echo "Installed Writ V2 Core in $prefix"
