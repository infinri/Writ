#!/bin/bash
# Run on the owner laptop after independently confirming the build VM stopped.
set -euo pipefail
test "$#" -eq 2 || {
  echo "usage: $0 STOPPED_BUILD_OVERLAY NEW_OUTPUT_DIRECTORY" >&2
  exit 2
}
overlay=$(realpath -e "$1")
test -f "$overlay"
umask 077
mkdir "$2"
output=$(realpath -e "$2")
trap 'rm -f -- "$output/diagnostic.qcow2" "$output/image-info.json" "$output/SHA256SUMS"; rmdir -- "$output"' EXIT
qemu-img convert -f qcow2 -O qcow2 "$overlay" "$output/diagnostic.qcow2"
qemu-img check -f qcow2 "$output/diagnostic.qcow2"
qemu-img info -f qcow2 --backing-chain --output=json "$output/diagnostic.qcow2" > "$output/image-info.json"
python3 - "$output/image-info.json" <<'PY'
import json, sys
with open(sys.argv[1]) as source:
    chain = json.load(source)
if len(chain) != 1:
    raise SystemExit("sealed image has an external dependency")
image = chain[0]
if (
    image["format"] != "qcow2"
    or image.get("backing-filename")
    or image.get("format-specific", {}).get("data", {}).get("data-file")
):
    raise SystemExit("sealed image has an external dependency")
PY
chmod 0444 "$output/diagnostic.qcow2"
cd "$output"
sha256sum diagnostic.qcow2 image-info.json > SHA256SUMS
sha256sum -c SHA256SUMS
trap - EXIT
