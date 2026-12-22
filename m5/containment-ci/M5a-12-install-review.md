# M5a-12 protected host installation

M5a-12 is open. The owner manifest and Git bundle verified against base commit
`f3e17050858ceab69ac50559e536abec00b3c5d1`. The owner overlay consists of one
tracked edit to `README.md` and 18 untracked paths. The reconstructed Git
status matched the owner record exactly. This archive is a modified candidate.
`LOCAL-CHANGES.patch` compares it with the reconstructed owner overlay.
`SHA256SUMS` records the candidate bytes.

The restored workflow and provisioning proposal are retained as owner records.
The earlier private Actions workflow remains inactive under D-047.

[Guest image build and qualification prerequisites](guest/BUILD.md). Stop at staging while the complete live matrix is pending.

Use these commands with a reviewed candidate containing the observer ACL and
persistent receipt changes below. Earlier staging archives retain their own
installation instructions.

The observer has its own primary group. Named access grants it search on the
state directory and read access to the ledger. Its service also mounts the
ledger read-only. Verify the account and unit boundaries before commissioning.
Confirm on the owner side that any Docker socket available to the development
agent is confined to the sandbox.

## Installation boundary

**Ready to stage.** The archive includes the controller, publisher, watchdog,
and all three backend executables. The launcher uses a dedicated transient
systemd service and a credential-free, networkless qcow2 guest. The stopped
disk is read through a separate libguestfs service with bounded output. The
destructor targets the exact transient units and private storage namespace,
checks the ledger binding and ownership marker, and preserves signed evidence.
A separate, read-only observer identity checks systemd, cgroup and storage
inventories before using its own systemd signing credential. The observer
stores signed receipts under `/var/lib/writ-ci-observer/receipts` so they
survive reboot. This profile creates no ephemeral credentials or external
registrations.

**Required before activation.** Use a reviewed, pristine amd64 CI image with a
root-owned, runner-immutable `writ-ci-containment.service` and its complete
matrix driver. The supplied guest runner is diagnostic. The complete driver and a qualified image are still pending. The service must read `binding.json` and `source.tar`
from the read-only NoCloud `cidata` media, validate the source and run every
pinned manifest row, write only canonical evidence to
`/var/lib/writ-ci/result.json`, and shut down the guest. The exact result
object has fields `binding` (the issued binding) and `results` (the measured
matrix). A green fixture or guest-generated list of expected outputs cannot
qualify the gate. The controller independently validates the schema and
matrix and signs only after a clean VM exit and successful stopped-disk read.
It preserves the bounded stopped-disk result at
`/var/lib/writ-ci-host/evidence/RUN_ID/stopped-disk-result.json` with
root-only access even when matrix validation fails. If the guest reports a
broker interruption pass, the isolated stopped-disk reader also requires
the canonical, attempt-bound `broker-crash.json` and retains it beside the
matrix record. It also retains the attempt-bound `observations.json` from
the stopped disk, with reference reports, desktop measurements and any
generated deployment proof.

Execution requires acknowledged pending for the exact attempt. A status POST
must be followed by matching remote readback on the current PR before the
publisher records acknowledgement. Terminal
status writes require the same current remote pending status. An unresolved
write fences admission. Retry the same unit to reconcile matching readback.
After watchdog cleanup, the protected publisher can reconcile the durable
intent for the failed attempt. It verifies the signed absence receipt, the
original synthetic SHA and parents, and the publisher App identity. An
acknowledged status for that attempt can be superseded with failure on its
bound SHA, including after the PR advances. An already visible failure is
reconciled without another write. The intent clears only after matching
readback. An unresolved, foreign, or newer attempt status leaves admission
fenced.

From the protected laptop administrator terminal after watchdog recovery:

```sh
sudo systemctl start "writ-m5a12-recover-publication@$run_id.service"
sudo journalctl -u "writ-m5a12-recover-publication@$run_id.service" --no-pager
```

Successful recovery reports the original SHA, run ID, App ID and
`"state": "failure"`. If that SHA remains current, use the Stage 1 verifier
for the exact run ID and expect `"merge_state": "blocked"`. If the recovery
unit refuses unresolved or foreign readback, preserve the ledger, leave
admission fenced, and inspect the exact SHA and PR with owner-authenticated
read-only GitHub access.

Use root-owned program directories, protected ledger and input directories, and distinct owner, controller and observer signer keys. The agent receives access only to the owner's narrow broker, when supplied. The workflow uses the networkless host-supervised attempt format. The prior numerical run/attempt and JIT rendering is retired for this path. Drain and independently verify cleanup of any prior active attempts before switching receipt formats.

## Review findings and activation prerequisites

- The production host route admits a peer through its configured UID binding,
  accepts only `runner.evaluate`, and seals the proposal within the service.
  The broker reads the scoped workflow revision while holding its execution
  fence. Command and policy inputs enter through protected operator files.
  Runner-attestation keys use a separate purpose and ledger revocation
  checks. The broker reconciles before the acceptors start. Launcher peer
  and pin verification happens during dispatch.
- The new image build installs the guest matrix from the exact verified
  source archive and checks the complete expected build-input hash list.
  The reference daemon install establishes an advisory service and the
  protected service ledger. A governed runner still requires the reviewed
  immutable-deployment proof, protected runner settings and registry,
  workflow and evaluator enrollment, and authorized original and successor
  proposals. The deployment proof requires genuine launcher and desktop
  observations. Establish those with the advisory daemon first, then exercise
  the production broker using the completed proof and protected inputs.
- The ledger fences local execution on signed single-use admission and
  remotely acknowledged pending status. The owner facts file lives in the
  root-controlled configuration directory. The reader checks root ownership
  and file mode on the opened descriptor. Local retries
  can reconcile a matching remote status without another POST. Live
  GitHub enforcement, correct publisher attribution and rollback of a
  published success still require the protected owner environment.
- Destruction resolves only the bound attempt's systemd units and
  verified storage directory. The observer checks systemd, cgroup and storage
  state directly under its own account, then persists its
  signed receipt. The publisher independently verifies both signatures
  before success. Live checks must verify the observer and publisher
  effective identities and ACLs alongside the sandbox backend boundary.
- D-047's host-supervised design trusts the publisher with GitHub status
  writes and requires owner approval before resource acquisition. The shared
  SQLite file coordinates state and publication and gives both components
  file-level write access. The VM backend independently checks the
  root-private record of the consumed approval and claims its single use
  before creating resources. Keep publisher credentials outside the
  development and guest trust boundaries.
- Approval record write failures move the attempt to recovery. Once the
  single-use launch file exists, controller restart cannot reopen the claim.
  Cancellation before that file is created is fenced by the controller
  ledger. The destructive recovery path can clear an interrupted initial
  storage marker only if it matches a prefix of the exact approved record,
  has the protected launch claim, and is the directory's sole entry.
- The VM account owns its writable overlay. The reader and observer
  have group read access to the overlay and no write permission through
  the shared storage group.

## Owner commands

Run from the extracted archive in an independent administrator terminal on the
laptop. These commands assume Linux with systemd, Python 3.10+, OpenSSH,
OpenSSL, and an owner-authenticated GitHub CLI. On an existing installation,
stop admission, drain and independently verify teardown, and back up the
ledger, units, code and signed receipts before migrating. Older installations
write receipts under `/run/writ-ci-observer/receipts`. Preserve those files
before reboot or switching units. Commands below use a fresh layout.
The physical laptop can host all services. This bundle stages at `/opt/writ-ci-host-m5a12-r5` and preserves the previously staged prefix. Keep agent access limited to the
existing isolated sandbox and the owner-approved narrow broker, where installed.

```sh
bundle_root=$(pwd -P)
sha256sum -c SHA256SUMS
python3 -B -m unittest discover -s host-supervised
python3 -B -m unittest discover -s provisioning
sudo sh install/install.sh
for group in writ-ci-ledger writ-ci-storage; do
  getent group "$group" >/dev/null || sudo groupadd --system "$group"
done
for service_user in writ-publisher writ-ci-vm writ-ci-reader writ-ci-observer; do
  id "$service_user" >/dev/null 2>&1 ||
    sudo useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$service_user"
done
sudo install -d -o root -g writ-ci-storage -m 0750 /var/lib/writ-m5a12-attempts /var/lib/writ-ci-inputs
sudo install -d -o root -g root -m 0700 /etc/writ-ci-observer
sudo install -d -o root -g writ-publisher -m 0750 /var/lib/writ-publisher
sudo install -o root -g writ-publisher -m 0640 /dev/null /var/lib/writ-publisher/dummy-canary
sudo install -d -o root -g root -m 0755 /etc/writ-ci-host
sudo install -d -o root -g writ-ci-ledger -m 3770 /var/lib/writ-ci-host
sudo install -d -o root -g root -m 0700 /var/lib/writ-ci-owner-approvals
sudo install -d -o root -g writ-ci-ledger -m 2750 /var/lib/writ-ci-host/evidence
sudo install -d -o root -g root -m 0755 /usr/local/libexec/writ-m5a12
```

From the existing sandbox, check the dummy path without opening keys. Check
the full set of agent tool backends against the D-047 boundary in
`host-supervised/README.md` before proceeding. If a Docker socket is visible,
establish whether it is sandbox-scoped or host-rootful through the owner
configuration. Host-equivalent agent access blocks activation.

On the ordinary laptop terminal, check the authoritative configuration used
to create `writ-agent`. Confirm the Docker endpoint and every enabled tool
backend are sandbox-scoped and lack access to host Docker, host mounts and
devices. If the CLI's inspection commands differ by version, use `sbx --help`
to find its supported read-only commands. `sbx policy ls` and
`sbx port ls writ-agent` can corroborate policy and forwarding, but filesystem
or socket metadata alone cannot establish the Docker backend.

```sh
sbx --help
sbx policy ls
sbx port ls writ-agent
```

Record the effective sandbox configuration and backend scope from the owner's
configuration source. Require a sandbox-scoped Docker endpoint, no host mounts
or devices, and no agent tool connected to the owner environment. If the
endpoint scope is indeterminate, keep activation on hold.

The current development context reports `SANDBOX_NAME=writ-agent`,
`writ-agent` from the kernel hostname, and an overlay workspace at
`/home/agent/workspace`. Its UID map spans the full range. The laptop
checkout and `/dev/kvm` are absent from the observed paths. These observations
identify the current development context. The authoritative backend scope
still requires the owner-side configuration readback above.

From writ-agent, run these read-only checks once the owner has placed the
dummy canary. They should all exit zero.

```sh
id
test ! -r /var/lib/writ-publisher/dummy-canary
test ! -w /var/lib/writ-ci-host
test ! -w /opt/writ-ci-host-m5a12-r5
test ! -e /dev/kvm
```

On an Ubuntu laptop install and verify the host prerequisites.

```sh
sudo apt-get install acl qemu-system-x86 qemu-utils xorriso libguestfs-tools openssh-client openssl
sudo test -c /dev/kvm
test -f /sys/fs/cgroup/cgroup.controllers
/usr/bin/qemu-system-x86_64 --version
sudo -u writ-ci-reader /usr/bin/env LIBGUESTFS_BACKEND=direct LIBGUESTFS_BACKEND_SETTINGS=force_tcg libguestfs-test-tool
```

Install the public signer allowlists, protect the private controller and
observer keys, and activate the host services. Set the four placeholders to
the actual owner-reviewed paths and verified numeric App ID. These commands
assume the earlier controller was staged only and `/opt/writ-ci-host` is
absent. For an active installation, drain it under its existing controller
and back up the ledger and units before switching the symlink.

```sh
(
  set -eu
  cd "$bundle_root"
  public_signers_dir=/absolute/path/to/public-signer-allowlists
  controller_key=/absolute/protected/controller-key
  observer_key=/absolute/protected/observer-key
  app_id=REPLACE_WITH_VERIFIED_NUMERIC_APP_ID
  case "$app_id" in ''|*[!0-9]*) exit 2 ;; esac
  sudo test ! -e /opt/writ-ci-host
  sudo test ! -L /opt/writ-ci-host
  for role in owner controller observer; do
    sudo install -o root -g root -m 0644 "$public_signers_dir/$role.allowed" /etc/writ-ci-host/
  done
  sudo install -o root -g root -m 0600 "$controller_key" /etc/writ-ci-host/controller-key
  sudo install -o root -g root -m 0600 "$observer_key" /etc/writ-ci-observer/observer-key
  printf '%s\n' "$app_id" | sudo tee /etc/writ-ci-host/publisher-app-id >/dev/null
  for verb in execute-attempt destroy-attempt request-absence-observation; do
    sudo test ! -e "/usr/local/libexec/writ-m5a12/$verb"
    sudo install -o root -g root -m 0755 "/opt/writ-ci-host-m5a12-r5/libexec/$verb" /usr/local/libexec/writ-m5a12/
  done
  sudo ln -s /opt/writ-ci-host-m5a12-r5 /opt/writ-ci-host
  sudo /usr/bin/python3 -EBs /opt/writ-ci-host/host-supervised/controller.py restart
  sudo chown root:writ-ci-ledger /var/lib/writ-ci-host/controller.sqlite
  sudo chmod 0660 /var/lib/writ-ci-host/controller.sqlite
  sudo setfacl -m u:writ-ci-observer:--x /var/lib/writ-ci-host
  sudo setfacl -m u:writ-ci-observer:r-- /var/lib/writ-ci-host/controller.sqlite
  sudo install -m 0644 install/writ-m5a12-*.service install/writ-m5a12-*.timer /etc/systemd/system/
  sudo install -m 0644 install/writ-m5a12-observer.conf /etc/tmpfiles.d/
  sudo systemd-tmpfiles --create /etc/tmpfiles.d/writ-m5a12-observer.conf
  sudo systemd-analyze verify /etc/systemd/system/writ-m5a12-*.service /etc/systemd/system/writ-m5a12-*.timer
  case " $(id -nG writ-ci-observer) " in *' writ-ci-ledger '*) exit 2 ;; esac
  sudo -u writ-ci-observer test -r /var/lib/writ-ci-host/controller.sqlite
  sudo -u writ-ci-observer test ! -w /var/lib/writ-ci-host/controller.sqlite
  sudo -u writ-ci-observer test ! -w /var/lib/writ-ci-host
  sudo -u writ-ci-observer test -w /var/lib/writ-ci-observer/receipts
  sudo -u writ-publisher -g writ-ci-ledger test -r /var/lib/writ-ci-observer/receipts
  sudo -u writ-publisher -g writ-ci-ledger test ! -w /var/lib/writ-ci-observer/receipts
  sudo -u writ-publisher -g writ-ci-ledger test -w /var/lib/writ-ci-host/controller.sqlite
  sudo -u writ-publisher -g writ-ci-ledger test ! -w /var/lib/writ-ci-host/evidence
  sudo systemctl daemon-reload
  sudo systemctl enable --now writ-m5a12-watchdog.timer
)
```

Only after the isolation test passes, provision the real key on the laptop,
using owner-protected source paths and root-only destination files.

```sh
sudo install -o root -g root -m 0600 /absolute/protected/publisher.pem /var/lib/writ-publisher/publisher.pem
sudo install -o root -g root -m 0600 /absolute/protected/publisher-client-id /var/lib/writ-publisher/publisher-client-id
```

For each rehearsal start with a new owner-only working directory. Prepare
the uncompressed Git archive from the exact synthetic merge SHA using
`git -C /path/to/trusted-checkout archive --format=tar --output=/absolute/path/to/source.tar TESTED_SHA` and use the immutable
reviewed guest image. Set the control SHA to the reviewed revision actually
installed on the protected controller. The resolver hashes these inputs and
uses authenticated GitHub reads for PR facts. The backend independently
checks archive provenance, image digest and installed control revision before
acquiring any resources. Refresh facts again immediately before consuming
approval. Apply and verify the reviewed Stage 1 ruleset using the dedicated
App ID before live testing.

```sh
set -eu
bundle_root=$PWD
work=$(mktemp -d)
cd "$work"
umask 077
pr=REPLACE_WITH_REHEARSAL_PR_NUMBER
control_sha=REPLACE_WITH_REVIEWED_INSTALLED_CONTROL_SHA
source_archive=/absolute/path/to/reviewed-source-archive
image=/absolute/path/to/reviewed-guest-image
trusted_checkout=/home/lucio.saldivar/workspaces/Writ
ctl=/opt/writ-ci-host/host-supervised/controller.py
resolve=/opt/writ-ci-host/host-supervised/resolve_facts.py
app_id=$(cat /etc/writ-ci-host/publisher-app-id)
sha=$(git get-tar-commit-id < "$source_archive")
python3 -B "$bundle_root/provisioning/verify_stage1.py" "$app_id" "$pr" "$sha" absent
image_digest=$(sha256sum < "$image" | cut -d ' ' -f 1)
archive_digest=$(sha256sum < "$source_archive" | cut -d ' ' -f 1)
sudo install -o root -g writ-ci-storage -m 0440 "$image" "/var/lib/writ-ci-inputs/$image_digest.qcow2"
sudo install -o root -g root -m 0400 "$source_archive" "/var/lib/writ-ci-inputs/$archive_digest.tar"
printf '%s\n' "$control_sha" | sudo tee /etc/writ-ci-host/control-revision >/dev/null
refresh_facts() {
  /usr/bin/python3 -EBs "$resolve" "$pr" "$control_sha" "$source_archive" "$image" \
    --trusted-checkout "$trusted_checkout" > current-facts.json &&
  sudo install -o root -g root -m 0600 current-facts.json /etc/writ-ci-host/.current-facts.new &&
  sudo mv -fT /etc/writ-ci-host/.current-facts.new /etc/writ-ci-host/current-facts.json
}
refresh_facts
sudo /usr/bin/python3 -EBs "$ctl" issue > approval.json
cat approval.json
ssh-keygen -Y sign -f /absolute/path/to/owner-key -n writ-m5a12-approval-v1 approval.json
refresh_facts
run_id=$(sudo /usr/bin/python3 -EBs "$ctl" consume approval.json approval.json.sig)
sudo systemctl start "writ-m5a12-pending@$run_id.service"
python3 -B "$bundle_root/provisioning/verify_stage1.py" "$app_id" "$pr" "$sha" pending --run-id "$run_id"
sudo systemctl start "writ-m5a12-execute@$run_id.service"
sudo systemctl start "writ-m5a12-publish@$run_id.service"
python3 -B "$bundle_root/provisioning/verify_stage1.py" "$app_id" "$pr" "$sha" success --run-id "$run_id"
sudo journalctl -u "writ-m5a12-pending@$run_id.service" -u "writ-m5a12-execute@$run_id.service" -u "writ-m5a12-publish@$run_id.service" --no-pager
```

The verification output identifies the rehearsal PR, synthetic merge SHA,
ruleset and publisher App ID. Pending and terminal reads include the exact
controller run ID. The merge state must be `blocked` for `absent`, `pending`,
`failed`, `stale` and `wrong-app`, and `clean` for `success`.

After a qualified success, retain its SHA and run ID. In the trusted Writ
checkout, push a reviewed tree-preserving marker commit to the same rehearsal
branch to obtain a new synthetic SHA. Recheck its parents and wait for the six
ordinary checks. On the laptop, verify the stale result before submitting any
containment status on the new SHA. Then exercise the wrong-publisher case on
that SHA with the owner's existing commit-status authority, separate from the
dedicated publisher App.

```sh
verify="$bundle_root/provisioning/verify_stage1.py"
python3 -B "$verify" "$app_id" "$pr" "$new_sha" stale \
  --stale-sha "$previous_success_sha" --run-id "$previous_success_run_id"
gh api --hostname github.com --method POST "repos/infinri/Writ/statuses/$new_sha" \
  -f state=success -f context=writ/isolated-containment -f description='M5a-12 wrong-publisher rehearsal'
python3 -B "$verify" "$app_id" "$pr" "$new_sha" wrong-app
```

Retain both readbacks with the ordinary check observations. The stale readback
reports both SHA values and the earlier controller run ID. Both readbacks
must report `"merge_state": "blocked"`. Close the rehearsal PR after evidence
collection.

## Qualification and rollback

- Use disposable dummy canaries. Record that duplicate and expired admissions, changed SHA or attempt, and fabricated, late and replayed evidence fail. Interrupt after VM resources are acquired, restart the controller, and confirm watchdog retries and independent signed readback. Keep the watchdog enabled until destruction is verified.
- For a dedicated interrupted rehearsal, start the execute unit with `sudo systemctl start --no-block "writ-m5a12-execute@$run_id.service"`. After the owner observes a dummy VM resource, run `sudo systemctl stop "writ-m5a12-execute@$run_id.service"` and `sudo /usr/bin/python3 -EBs "$ctl" restart`. Wait for watchdog cleanup and confirm the independent receipt. Then run `sudo systemctl start "writ-m5a12-failure@$run_id.service"` and `python3 -B "$bundle_root/provisioning/verify_stage1.py" "$app_id" "$pr" "$sha" failed --run-id "$run_id"`. Verify that stale and wrong-App success both leave the PR blocked. Read back the exact qualified SHA's status, run ID, App attribution and applicable ruleset before recording that the containment requirement clears.
- To roll back, stop new admission through the owner broker. From the laptop
  administrator terminal, stop the pending, execute, publish and failure units
  for the bound attempt and let the watchdog finish cleanup. Retain the
  ledger, stopped-disk records and signed receipts. Preserve the branch rule.
  If a success was published in error, close the affected rehearsal and
  verify the exact remote SHA and context before returning it to service.

```sh
for phase in pending execute publish failure recover-publication; do
  sudo systemctl stop "writ-m5a12-$phase@$run_id.service"
done
sudo /usr/bin/python3 -EBs "$ctl" restart
```

After independent absence verification, disable the watchdog and remove the
active unit registrations and symlink from that terminal. Preserve the
earlier staged prefixes and installation archives.

```sh
test "$(readlink /opt/writ-ci-host)" = /opt/writ-ci-host-m5a12-r5
sudo systemctl disable --now writ-m5a12-watchdog.timer
for unit in watchdog.timer watchdog.service pending@.service execute@.service observe@.service publish@.service failure@.service recover-publication@.service; do
  sudo rm "/etc/systemd/system/writ-m5a12-$unit"
done
sudo rm /opt/writ-ci-host /etc/tmpfiles.d/writ-m5a12-observer.conf
sudo setfacl -x u:writ-ci-observer /var/lib/writ-ci-host/controller.sqlite /var/lib/writ-ci-host /var/lib/writ-ci-observer
for verb in execute-attempt destroy-attempt request-absence-observation; do
  sudo rm "/usr/local/libexec/writ-m5a12/$verb"
done
sudo systemctl daemon-reload
```
