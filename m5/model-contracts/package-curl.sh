#!/usr/bin/env bash
# Stage the exact reviewed curl executable for a managed-model installation.
set -euo pipefail

profile=
if [[ ${1-} == --runtime-profile && $# -eq 8 ]]; then
    profile=$2
    profile_sha256=$3
    shift 3
    if [[ ! -f $profile || ! $profile_sha256 =~ ^[0-9a-f]{64}$ ]]; then
        echo "invalid reviewed curl runtime profile or SHA-256" >&2
        exit 2
    fi
fi
if [[ $# -ne 3 && $# -ne 5 ]]; then
    echo "usage: $0 [--runtime-profile REVIEWED_PROFILE PROFILE_SHA256] REVIEWED_EXECUTABLE EXPECTED_SHA256 NEW_BUNDLE_DIRECTORY [REVIEWED_CA_BUNDLE CA_SHA256]" >&2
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
        rm -f -- "$stage/curl" "$stage/ca.pem" "$stage/SHA256SUMS" "$stage/runtime-profile.json"
        rm -f -- "$stage/curl-verified" "$stage/curl-runtime.py"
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
if [[ -n $profile ]]; then
    install -m 0644 -- "$(dirname -- "${BASH_SOURCE[0]}")/curl-runtime.py" "$stage/curl-runtime.py"
    cat > "$stage/curl-verified" <<'LAUNCHER'
#!/bin/sh
set -eu
bundle=${0%/*}
LAUNCHER
    printf 'exec /usr/bin/python3 -IB "$bundle/curl-runtime.py" --bundle "$bundle" launch %s "$@"\n' "$profile_sha256" >> "$stage/curl-verified"
    chmod 0755 "$stage/curl-verified"
    (cd -- "$stage" && sha256sum curl-runtime.py curl-verified) >> "$stage/SHA256SUMS"
    install -m 0644 -- "$profile" "$stage/runtime-profile.json"
    printf '%s  runtime-profile.json\n' "$profile_sha256" >> "$stage/SHA256SUMS"
fi
if ! (cd -- "$stage" && sha256sum --check --status SHA256SUMS); then
    echo "staged files did not match the reviewed SHA-256 values" >&2
    exit 2
fi
if [[ -n $profile ]]; then
    /usr/bin/python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/curl-runtime.py" \
        --bundle "$stage" verify "$stage/runtime-profile.json" --profile-sha256 "$profile_sha256"
fi
chmod 0644 -- "$stage/SHA256SUMS"
chmod 0755 -- "$stage"

mv -nT -- "$stage" "$bundle"
if [[ -d $stage ]]; then
    echo "bundle destination already exists" >&2
    exit 2
fi
