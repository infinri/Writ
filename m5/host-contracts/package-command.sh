#!/usr/bin/env bash
# Stage a host command from locked workspace build outputs and reviewed bindings.
set -euo pipefail
export LC_ALL=C

if [[ $# -ne 5 ]]; then
    echo "usage: $0 CARGO_TARGET_DIR {debug|release} SOCKET SERVICE_UID OUTPUT" >&2
    exit 2
fi

target=$1
profile=$2
socket=$3
uid=$4
output=$5
if [[ $profile != debug && $profile != release ]]; then
    echo "expected debug or release build outputs" >&2
    exit 2
fi
# The Linux sockaddr_un pathname has 108 bytes including the terminator.
if [[ $socket != /* || ${#socket} -gt 107 || ! $uid =~ ^[1-9][0-9]{0,9}$ ]] ||
    (( uid >= 4294967295 )); then
    echo "expected an absolute Linux Unix socket path and a non-root service UID" >&2
    exit 2
fi
: "${SQLITE3_LIB_DIR:?set the reviewed static SQLite library directory}"
if [[ -e $output || -L $output ]]; then
    echo "host command destination already exists: $output" >&2
    exit 1
fi

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
build="$target/$profile"
stage=$(mktemp -d -- "$(dirname -- "$output")/.writ-host.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT

rustc --edition=2021 -D warnings --crate-name writ_host_adapter --crate-type lib \
    -C opt-level=2 "$source_dir/lib.rs" -L "dependency=$build/deps" \
    --extern "writ_kernel=$build/libwrit_kernel.rlib" \
    --extern "writ_rpc=$build/libwrit_rpc.rlib" \
    -o "$stage/libwrit_host_adapter.rlib"
WRIT_HOST_SOCKET="$socket" WRIT_HOST_SERVICE_UID="$uid" \
    rustc --edition=2021 -D warnings -C opt-level=2 "$source_dir/command_main.rs" \
    -L "dependency=$build/deps" -L "native=$SQLITE3_LIB_DIR" \
    --extern "writ_host_adapter=$stage/libwrit_host_adapter.rlib" \
    --extern "writ_kernel=$build/libwrit_kernel.rlib" \
    --extern "writ_service=$build/libwrit_service.rlib" \
    -o "$stage/writ-host"

# The temporary directory shares the destination filesystem. Link atomically
# so a concurrent publisher cannot replace a candidate at the same path.
ln -T -- "$stage/writ-host" "$output"
