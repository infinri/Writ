#!/usr/bin/env bash
# Stage the exact reviewed curl executable for a managed-model installation.
set -euo pipefail

if [[ $# -ne 3 && $# -ne 5 ]]; then
    echo "usage: $0 REVIEWED_EXECUTABLE EXPECTED_SHA256 NEW_BUNDLE_DIRECTORY [REVIEWED_CA_BUNDLE CA_SHA256]" >&2
    exit 2
fi
if [[ $# -eq 5 && ( ! -f $4 || ! $5 =~ ^[0-9a-f]{64}$ ) ]]; then
    echo "invalid reviewed CA bundle or SHA-256" >&2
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
        rm -f -- "$stage/curl" "$stage/ca.pem" "$stage/SHA256SUMS"
        if [[ -d $stage/empty-ca-directory ]]; then
            rmdir -- "$stage/empty-ca-directory"
        fi
        rmdir -- "$stage"
    fi
}
trap cleanup EXIT

install -m 0755 -- "$executable" "$stage/curl"
printf '%s  curl\n' "$expected" > "$stage/SHA256SUMS"
if [[ $# -eq 5 ]]; then
    install -m 0644 -- "$4" "$stage/ca.pem"
    install -d -m 0555 -- "$stage/empty-ca-directory"
    printf '%s  ca.pem\n' "$5" >> "$stage/SHA256SUMS"
fi
if ! (cd -- "$stage" && sha256sum --check --status SHA256SUMS); then
    echo "staged files did not match the reviewed SHA-256 values" >&2
    exit 2
fi
chmod 0644 -- "$stage/SHA256SUMS"
chmod 0755 -- "$stage"

mv -nT -- "$stage" "$bundle"
if [[ -d $stage ]]; then
    echo "bundle destination already exists" >&2
    exit 2
fi
