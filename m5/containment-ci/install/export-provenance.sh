#!/bin/sh
# Run on the owner side against the checkout that supplied the isolated snapshot.
set -eu
checkout=${1:?usage: export-provenance.sh TRUSTED_CHECKOUT NEW_OUTPUT_DIRECTORY}
output=${2:?provide a new output directory}
checkout=$(git -C "$checkout" rev-parse --show-toplevel)
output=$(realpath -m -- "$output")
case "$output/" in
    "$checkout/m5/containment-ci/"*) echo "output must be outside the exported subtree" >&2; exit 2 ;;
esac
base=$(git -C "$checkout" rev-parse --verify 'HEAD^{commit}')
umask 077
mkdir "$output"
output=$(cd "$output" && pwd)
printf '%s\n' "$base" > "$output/base-commit"
git -C "$checkout" bundle create "$output/source.bundle" HEAD
git -C "$checkout" bundle list-heads "$output/source.bundle" > "$output/bundle-heads"
test "$(cut -d ' ' -f 1 "$output/bundle-heads")" = "$base"
git -C "$checkout" status --porcelain=v1 --untracked-files=all -- m5/containment-ci > "$output/source-status"
git -C "$checkout" diff --binary "$base" -- m5/containment-ci > "$output/source-local.patch"
git -C "$checkout" ls-files --others --exclude-standard -z -- m5/containment-ci > "$output/untracked-paths"
tar -C "$checkout" --no-recursion --null -czf "$output/untracked-source.tar.gz" -T "$output/untracked-paths"
(
    cd "$output"
    sha256sum base-commit source.bundle bundle-heads source-status source-local.patch \
        untracked-paths untracked-source.tar.gz > SHA256SUMS
    sha256sum -c SHA256SUMS
)
