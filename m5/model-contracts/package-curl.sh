#!/usr/bin/env bash
# Stage the exact reviewed curl executable for a managed-model installation.
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "usage: $0 REVIEWED_EXECUTABLE EXPECTED_SHA256 NEW_BUNDLE_DIRECTORY" >&2
    exit 2
fi

executable=$1
expected=$2
bundle=$3
if [[ ! -f $executable || ! -x $executable || ! $expected =~ ^[0-9a-f]{64}$ ||
      -e $bundle || -L $bundle ]]; then
    echo "invalid executable, reviewed SHA-256, or bundle destination" >&2
    exit 2
fi

stage=$(mktemp -d -- "$(dirname -- "$bundle")/.writ-curl.XXXXXXXX")
cleanup() {
    if [[ -d $stage ]]; then
        rm -f -- "$stage/curl" "$stage/SHA256SUMS"
        rmdir -- "$stage"
    fi
}
trap cleanup EXIT

install -m 0755 -- "$executable" "$stage/curl"
printf '%s  curl\n' "$expected" > "$stage/SHA256SUMS"
if ! (cd -- "$stage" && sha256sum --check --status SHA256SUMS); then
    echo "staged curl did not match the reviewed SHA-256" >&2
    exit 2
fi
chmod 0644 -- "$stage/SHA256SUMS"
chmod 0755 -- "$stage"

mv -nT -- "$stage" "$bundle"
if [[ -d $stage ]]; then
    echo "bundle destination already exists" >&2
    exit 2
fi
