# Disposable namespace and identity diagnostic

Run this diagnostic to measure the pinned Ubuntu 24.04 bubblewrap, kernel,
AppArmor and systemd behavior used by
`P-NET-CONTROL`, `P-PID-CONTROL` and `P-JOB-IDENTITY-CONTROL`. It uses the
fault-image case producers with a local diagnostic seed. Keep its records
outside the protected ledgers and publication inputs. The signed qualification
trial uses the [protected fault sequence](FAULT-EVIDENCE.md).

## Build and run

Use the reviewed rehearsal PR, its current synthetic merge commit, the
authenticated package snapshot, the four independently digested launcher
artifacts and two sealed images from the [guest build](BUILD.md). The
fault image uses the seven-argument build form with the verified fault
stage and its reviewed checksum manifest digest. It contains the dedicated
fault service and the stock and fault launcher pairs at distinct paths.

In the **owner laptop shell**, use the existing ordinary-user KVM setup.
Have `qemu-system-x86_64`, `qemu-img`, `xorriso`, `guestfish`, `virt-log`,
and the read-only GitHub access used to resolve the current PR facts.
The seed contains the reviewed source archive and public PR and artifact
identities. Start with these shell variables set to verified values.

- `bundle_root` is the reviewed containment CI bundle.
- `trusted_checkout` is the trusted checkout with the synthetic merge ref fetched.
- `pr`, `tested_sha`, and `control_sha` are the reviewed PR number, synthetic merge SHA, and control revision.
- `ordinary_image`, `fault_image`, and `fault_stage` are absolute paths to the reviewed inputs.
- `ordinary_image_sha`, `fault_image_sha`, and `fault_manifest_sha` are the corresponding independently verified SHA-256 values.

```bash
set -euo pipefail
umask 077
test -r /dev/kvm && test -w /dev/kvm
test "$ordinary_image_sha" != "$fault_image_sha"
printf '%s  %s\n' "$ordinary_image_sha" "$ordinary_image" | sha256sum -c --strict
printf '%s  %s\n' "$fault_image_sha" "$fault_image" | sha256sum -c --strict
trial=$(mktemp -d "${TMPDIR:-/tmp}/writ-m5a12-ns-diag.XXXXXX")
mkdir "$trial/seed"
python3 -B "$bundle_root/development/fault-artifacts.py" \
  "$fault_stage" "$tested_sha" "$fault_manifest_sha" > "$trial/artifacts.json"
python3 -B "$bundle_root/host-supervised/resolve_facts.py" "$pr" "$control_sha" \
  "$fault_stage/source.tar" "$ordinary_image" --trusted-checkout "$trusted_checkout" > "$trial/facts.json"
PYTHONPATH="$bundle_root/host-supervised" python3 -B - \
  "$trial" "$fault_image_sha" "$tested_sha" "$fault_stage/source.tar" <<'PY'
import json
from pathlib import Path
import secrets
import shutil
import sys
import time
from gate_evidence import check_binding, encode

trial = Path(sys.argv[1])
seed = trial / "seed"
facts = json.loads((trial / "facts.json").read_text())
pins = json.loads((trial / "artifacts.json").read_text())
if facts["source_sha"] != sys.argv[3] or facts["source_archive_sha256"] != pins["source_archive_sha256"]:
    raise SystemExit("reviewed PR or source archive changed")
now = int(time.time())
parent = facts | {"issued": now, "expires": now + 300, "run_id": secrets.token_hex(32)}
child = parent | {"run_id": secrets.token_hex(32), "image_sha256": sys.argv[2]}
for binding in (parent, child):
    check_binding(binding)
artifacts = pins["ordinary"] | {"faults/" + name: sha for name, sha in pins["fault"].items()}
cases = sorted(("P-NET-CONTROL", "P-PID-CONTROL", "P-JOB-IDENTITY-CONTROL"))
plan = {"contract": "writ-m5a12-fault-plan/1", "parent_binding": parent,
        "child_binding": child, "artifacts": artifacts, "cases": cases}
(seed / "binding.json").write_bytes(encode(child))
(seed / "fault-plan.json").write_bytes(encode(plan))
(seed / "meta-data").write_text("instance-id: writ-ns-diagnostic-" + child["run_id"] + "\n")
(seed / "user-data").write_text("""#cloud-config
ssh_pwauth: false
disable_root: true
runcmd:
  - [install, -d, -m, '2755', -o, root, -g, systemd-journal, /var/log/journal]
  - [journalctl, --flush]
  - [systemctl, start, writ-ci-fault-qualification.service]
""")
shutil.copyfile(sys.argv[4], seed / "source.tar")
PY
xorriso -as mkisofs -quiet -V cidata -J -R -o "$trial/seed.iso" "$trial/seed"
qemu-img create -f qcow2 -F qcow2 -b "$fault_image" "$trial/guest.qcow2"
printf 'Diagnostic directory %s\n' "$trial"
qemu-system-x86_64 -name writ-m5a12-ns-diag -machine q35,accel=kvm -cpu host \
  -smp 2 -m 4096 -display none -serial stdio -monitor none -nic none \
  -sandbox on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny \
  -drive "file=$trial/guest.qcow2,if=virtio,format=qcow2" \
  -drive "file=$trial/seed.iso,media=cdrom,format=raw,readonly=on"
```

The QEMU console shows the automatic boot and poweroff. Use networkless
QEMU with the seed ISO and overlay as its only added drives. A terminal
with an exited QEMU foreground process and no remaining QEMU process for
that exact overlay establishes when to read it.

In the **same owner laptop shell, after QEMU exits**:

```bash
export LIBGUESTFS_BACKEND=direct LIBGUESTFS_BACKEND_SETTINGS=force_tcg
virt-log -a "$trial/guest.qcow2" > "$trial/guest.log"
grep -E 'writ-ci-fault-qualification|writ-job-launcher:' "$trial/guest.log" || true
guestfish --ro --format=qcow2 -a "$trial/guest.qcow2" -i \
  download /var/lib/writ-ci/fault-report.json "$trial/diagnostic-report.json"
python3 -m json.tool "$trial/diagnostic-report.json"
```

Collect the journal even when the read-only download finds no report.
The producers require all three assigned cases before writing a report.

- Network evidence should show the stock launcher refusing both endpoints
  before and after the comparison. The fault launcher and workload should
  share the guest network namespace. Expect independent TCP and abstract
  socket nonce exchanges, an abstract peer in the exact job cgroup with the
  observed workload as its parent, and listener/address cleanup.
- PID evidence should show the same inert process identity hidden from both
  stock jobs. Expect a successful fault job in the guest PID namespace, a
  read-only inherited procfs view, that exact process's start time and
  visibility, signal refusal, and verified job and process cleanup. A
  mount or start refusal leaves the measurement open.
- Identity evidence should show two distinct pinned launcher invocations.
  The skipped-groups job should produce a supplementary-group refusal for
  the exact pre-gate child set and finish with `start_failed` before any
  `started` message. The early-EOF job should produce the injected pre-gate
  refusal and early-close record, then the observer must see the exact live
  workload and workspace marker without a `started` message. Both trials
  require successful cgroup and workspace cleanup and a healthy stock
  successor.

Keep the diagnostic report, journal, reviewed artifact identities and
input checksums. After copying the evidence and confirming QEMU is stopped,
delete only the diagnostic overlay and ISO using
`rm -- "$trial/guest.qcow2" "$trial/seed.iso"`. The sealed input images,
staged controller and evidence belong to the separate protected procedure.
