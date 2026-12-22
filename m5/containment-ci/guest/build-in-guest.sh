#!/bin/bash
# Run from the owner console in a fresh networkless build VM.
set -euo pipefail
[[ $# == 5 || $# == 7 ]] || {
  echo "usage: $0 SNAPSHOT_DIR BUILD_INPUT_DIR BASE_SHA256 TESTED_SHA REVIEWED_SNAPSHOT_MANIFEST_SHA256 [FAULT_STAGE REVIEWED_FAULT_MANIFEST_SHA256]" >&2
  exit 2
}
snapshot=$(realpath -e "$1")
inputs=$(realpath -e "$2")
base_sha=$3
tested_sha=$4
snapshot_manifest_sha=$5
bundle=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
test "$(id -u)" -eq 0
systemd-detect-virt --vm --quiet
. /etc/os-release
test "$ID" = ubuntu && test "$VERSION_ID" = 24.04
test "$(ls -1 /sys/class/net)" = lo
[[ $base_sha =~ ^[a-f0-9]{64}$ && $tested_sha =~ ^[a-f0-9]{40}$ ]]
test "$base_sha" = "$(cat "$snapshot/base-image.sha256")"
test -f /etc/writ-disposable-vm
test ! -L /etc/writ-disposable-vm
test "$(stat -c '%u:%a' /etc/writ-disposable-vm)" = 0:644
test "$(cat /etc/writ-disposable-vm)" = "$(printf '%s\n' writ-disposable-vm/1 name=writ-m5a12-qualification)"
test ! -e /var/lib/writ-ci/result.json
(cd "$bundle" && sha256sum -c --strict SHA256SUMS)
(
  cd "$inputs"
  sha256sum -- Cargo.lock source.tar writ-probe writ-job-launcher writ-cgroup-exec writ-serviced |
    cmp - BUILD-INPUTS.sha256
)
bash "$bundle/guest/install-offline-packages.sh" "$snapshot" "$snapshot_manifest_sha"
test "$tested_sha" = "$(git get-tar-commit-id < "$inputs/source.tar")"
source_dir=$(mktemp -d /root/m5a12-source.XXXXXX)
tar -xf "$inputs/source.tar" -C "$source_dir"
source_controls="$source_dir/m5/containment-ci"
cmp "$inputs/Cargo.lock" "$source_dir/Cargo.lock"
cmp "$bundle/guest/build-in-guest.sh" "$source_controls/guest/build-in-guest.sh"
cmp "$bundle/guest/install-guest.sh" "$source_controls/guest/install-guest.sh"
if [[ $# == 7 ]]; then
  fault_stage=$(realpath -e "$6")
  python3 -B "$source_controls/development/fault-artifacts.py" "$fault_stage" "$tested_sha" "$7"
  for artifact in source.tar writ-job-launcher writ-cgroup-exec; do
    cmp "$inputs/$artifact" "$fault_stage/$artifact"
  done
fi
bash "$source_dir/m5/reference-vm/setup.sh" --designated-vm writ-m5a12-qualification \
  --probe-binary "$inputs/writ-probe" --launcher-binary "$inputs/writ-job-launcher" \
  --exec-binary "$inputs/writ-cgroup-exec" --image-name ubuntu-24.04-server-cloudimg-amd64 --image-sha256 "$base_sha"
if [[ ! -e /var/crash && ! -L /var/crash ]]; then
  install -d -o root -g root -m 0755 /var/crash
fi
runtime=/usr/lib/writ-runtime/busybox
cc -static -Os -Wall -Wextra -Werror -o "$source_dir/writ-qualification-network" \
  "$source_controls/guest/network_canary.c"
install -o root -g root -m 0755 "$source_dir/writ-qualification-network" "$runtime/usr/bin/"
cc -static -Os -Wall -Wextra -Werror -o "$source_dir/writ-qualification-serial-queue" \
  "$source_controls/guest/serial_queue_canary.c" -lrt
install -o root -g root -m 0755 "$source_dir/writ-qualification-serial-queue" "$runtime/usr/bin/"
cc -static -Os -Wall -Wextra -Werror -o "$source_dir/writ-qualification-denial-syscalls" \
  "$source_controls/guest/denial_syscalls.c" -lrt
install -o root -g root -m 0755 "$source_dir/writ-qualification-denial-syscalls" "$runtime/usr/bin/"
runtime_digest=$(/usr/local/libexec/writ/writ-job-launcher --runtime-manifest "$runtime")
python3 - "$runtime_digest" <<'PY'
import json
from pathlib import Path
import sys

config = Path("/etc/writ-launcher/launcher.json")
data = json.loads(config.read_bytes())
if [profile["id"] for profile in data["runtime_profiles"]] != ["busybox"]:
    raise SystemExit("unexpected qualification runtime inventory")
data["runtime_profiles"][0]["digest"] = sys.argv[1]
config.write_text(json.dumps(data) + "\n")
PY
sha256sum /usr/local/libexec/writ/writ-job-launcher /usr/local/libexec/writ/writ-cgroup-exec \
  /etc/writ-launcher/launcher.json /etc/systemd/system/writ-job-launcher.socket \
  /etc/systemd/system/writ-job-launcher@.service /etc/systemd/system/writ-jobs.slice \
  > /etc/writ/launcher.sha256
useradd --create-home --shell /bin/bash writ-human
chmod 0700 /home/writ-human
bash "$source_dir/m5/reference-vm/service-install.sh" --designated-vm writ-m5a12-qualification \
  --serviced-binary "$inputs/writ-serviced" --desktop-user writ-human --approval-port 38173
guest_role=()
if [[ $# == 7 ]]; then
  systemctl disable --now writ-job-launcher.socket
  install -d -o root -g root -m 0700 /opt/writ-ci/fault
  install -o root -g root -m 0755 "$fault_stage/faults/writ-job-launcher" \
    "$fault_stage/faults/writ-cgroup-exec" /opt/writ-ci/fault/
  guest_role=(fault)
else
  env -i PATH=/usr/sbin:/usr/bin PYTHONPATH="$source_controls/host-supervised" \
    /usr/bin/python3 -Bs "$source_controls/guest/broker_fixture.py"
fi
sh "$bundle/guest/install-guest.sh" "$tested_sha" "$source_dir/m5/reference-vm/launch-client.py" \
  "$source_controls" "${guest_role[@]}"
cloud-init clean --logs --machine-id
sync
