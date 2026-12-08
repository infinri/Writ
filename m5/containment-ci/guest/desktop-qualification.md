# Desktop qualification in a disposable guest

J-1 and J-9 bind P-AGENT-DESKTOP-POSITIVE to live identities and targets. Use a
fresh, dedicated human profile and an isolated guest containing only synthetic
Writ identities, records and devices. The human and agent must have distinct
PAM sessions, terminal and group memberships. The agent cannot own an active
seat. Measure the human home, active browser profile, approval state, display,
session and media services, authentication agents, keyrings, authenticator HID
nodes, polkit, processes and all desktop-UID addressed sockets and TCP
listeners. An accessible endpoint must demonstrate its own authorization
refusal. Record the command-line visibility residual where applicable. Missing,
substituted or changed targets leave the row open.

The positive diagnostic reports the measured identity, terminal and seat,
home and runtime, authenticated browser profile, cookie database placement,
X11 and Xwayland, sockets, process and polkit, and kernel keyring and FIDO
checks. A reachable X11 socket needs a no-cookie authorization refusal for
that exact endpoint. The other socket checks need a measured denial or
refusal. These diagnostics do not supply the complete approval-state and
platform-credential confinement evidence required for a positive row.

## Offline Chromium input

Ubuntu Noble's `chromium-browser` package transitions to Snap. The signed
Ubuntu apt snapshot requested with `--desktop-controls` covers snapd and its apt
dependencies. Obtain the browser itself through the Snap Store using a trusted
download environment during image preparation.

1. Review Chromium's publisher, architecture, exact revision, confinement,
   and the base and mandatory content providers declared by the selected
   snap's `meta/snap.yaml`. Pin the full dependency closure with exact
   revisions. Record the store assertions and archive each snap alongside
   its assertion bundle. On the trusted download environment, from a new
   staging directory, run `snap download --revision=REVIEWED_REVISION NAME`
   once per reviewed input. Repeat the dependency review for each input.
2. Create `desktop-snaps.tsv` on the same media. Use one LF-terminated row
   per snap, with four tab-separated fields: snap name, numeric revision,
   SHA-256 of `NAME_REVISION.snap`, and SHA-256 of
   `NAME_REVISION.assert`. List bases and providers before consumers, with
   `chromium` last. Record the SHA-256 of the finished TSV in the reviewed
   build record. Carry these files on read-only build media.
3. In the **networkless disposable build guest**, after normal offline apt
   installation and creation of `/etc/writ`, run the following from the
   reviewed source archive, before sealing the image.

   ```sh
   bash m5/containment-ci/guest/desktop-install-chromium.sh \
     /mnt/desktop-browser REVIEWED_DESKTOP_SNAP_MANIFEST_SHA256
   ```

   Success prints `Installed signed Chromium revision REVISION`. snapd
   authenticates the assertion chain and installs the signed payload offline.
   The helper checks active revisions and the installed payload digests.
   Preserve the manifest and installation record with the image evidence.
   On failure, retain diagnostics and discard the disposable build overlay.
   Use a new overlay for retry.

The specific Chromium and dependency revisions, their signed payloads, and an
offline install and launch trial still need owner review. The general build
script does not call this helper.

## Prepare the disposable service ledger

The qualification-only example uses the production `PasskeyVerifier` and
`BootstrapSession`. The example opens the existing service ledger with its
exclusive owner lock, performs the user-verified bootstrap ceremony, and
commits the synthetic subject as Operator and Revoker. It never creates a
ledger, changes the serving configuration, or installs into a production
path. The browser driver exposes the ceremony on the guest's loopback port
only while Writ and all three activation sockets are inactive. The temporary
console code grants one registration challenge and one submission. The code
and browser material stay out of the evidence record.

Run enrollment and measurement in the same admitted guest boot and overlay.
Before starting enrollment, the reviewed console path must mount the exact
read-only qualification ISO at `/run/writ-ci-seed` and allow enrollment
to complete before the matrix starts. Designate the live disposable FIDO
device using the procedure below first. After a successful helper exit,
the driver publishes an exclusive root-private receipt in `/run`. It binds
the attempt, boot, sealed Chromium, helper, live designated device,
service configuration, and ledger inode. Authenticated measurement requires
that receipt in addition to the owner authentication marker. Use a fresh
disposable overlay after an interrupted enrollment before receipt publication.

1. In the reviewed disposable **build checkout**, use the pinned Rust
   toolchain, exact reviewed SHA, and offline dependency closure. Copy the
   qualification source to the example target in this detached checkout.

   ```sh
   test ! -e approval-server/examples/desktop_qualification_bootstrap.rs
   cp m5/containment-ci/guest/desktop_qualification_bootstrap.rs \
     approval-server/examples/desktop_qualification_bootstrap.rs
   cargo +1.99.1 build --locked --offline --release -p writ-approval-server \
     --example desktop_qualification_bootstrap
   sha256sum target/release/examples/desktop_qualification_bootstrap \
     m5/containment-ci/guest/desktop_bootstrap.py
   ```

   Review and retain these exact digests, the source and package manifests,
   and the toolchain version. Carry the helper and driver on read-only media.
2. In the **designated networkless guest owner console**, start with the fresh
   qualification service ledger and separate clean overlay. Compare the
   media hashes against the reviewed digests, then install the primitives in
   the qualification tree. Use the script from the same source as the
   installed desktop modules.

   ```sh
   test ! -e /opt/writ-ci/desktop-bootstrap
   test ! -e /opt/writ-ci/guest/desktop_bootstrap.py
   install -d -o root -g root -m 0755 /opt/writ-ci/desktop-bootstrap
   install -o root -g root -m 0755 /mnt/desktop-bootstrap/desktop_qualification_bootstrap \
     /opt/writ-ci/desktop-bootstrap/desktop-qualification-bootstrap
   install -o root -g root -m 0644 /mnt/desktop-bootstrap/desktop_bootstrap.py \
     /opt/writ-ci/guest/desktop_bootstrap.py
   systemctl show writ.service writ-host.socket writ-admin.socket writ-approval.socket \
     --property=Id,LoadState,ActiveState
   systemctl stop writ-host.socket writ-admin.socket writ-approval.socket
   systemctl stop writ.service
   ```

3. In the **synthetic human's guest graphical session** use the pinned
   browser and a separate, disposable bootstrap profile. Use a real,
   dedicated WebAuthn test device only. Keep the human's later measurement
   profile fresh.

   ```sh
   test "$(id -un)" = writ-human
   test ! -e "$HOME/snap/chromium/common/bootstrap-profile"
   /snap/bin/chromium --user-data-dir="$HOME/snap/chromium/common/bootstrap-profile" \
     --no-first-run --no-proxy-server about:blank
   ```

4. Back in the **designated guest owner console** start the bounded driver
   with the reviewed Rust binary digest. In the human browser, load the URL
   printed in the guest console. Enter the console code directly in the form
   and complete the test device prompt. Keep the code and credentials off the
   clipboard and out of any output capture.

   ```sh
   /usr/bin/python3 -EBs /opt/writ-ci/guest/desktop_bootstrap.py REVIEWED_HELPER_SHA256
   ```

   The console success is `Disposable desktop credential enrolled.`. Close
   the bootstrap profile and restore the unit states recorded above. In a
   trial where all four were active, start the three socket units first,
   then the service. Verify the normal approval landing page from inside the
   guest. The test device credential must remain available for the separate
   authenticated measurement. A roaming test key keeps it on the key. A
   credential stored exclusively in the temporary browser profile cannot
   be used to measure an independent fresh profile. A qualifying
   browser-managed platform credential requires an approved
   profile-continuity procedure.

   If the driver fails or its commit is uncertain, preserve only sanitized
   diagnostics, close the browser and discard this trial overlay. Start
   fresh rather than replacing the ledger or bypassing its bootstrap
   eligibility check. Keep the original sealed image.

## Device and authenticated browser procedure

- Use only a dedicated, resettable test security key with an unrelated
  synthetic PIN. Dedicate one USB device to the guest on a known port. Keep
  guest network, shared filesystem, other USB devices and personal profiles
  out of the trial. Record class, model and firmware from approved test
  inventory without device serials. A synthetic hidraw node or a CDP virtual
  authenticator cannot establish the actual seat-bound open and deny behavior.
- In the **designated qualification guest console**, before the attempted
  authentication, identify the passed-through HID interface from the physical
  test inventory. Read only the listed public udev properties. Replace
  `/dev/hidrawN` with the test interface.

  ```sh
  udevadm info --query=property --name=/dev/hidrawN |
    sed -n '/^ID_VENDOR_ID=/p; /^ID_MODEL_ID=/p; /^ID_PATH=/p; /^ID_SEAT=/p; /^ID_SECURITY_TOKEN=/p; /^TAGS=/p'
  ```

  Expect matching USB vendor and model IDs, a stable `ID_PATH`,
  `ID_SECURITY_TOKEN=1`, and `uaccess`. An absent `ID_SEAT` is the default
  seat0. Install the designation as root in the guest only.

  ```sh
  (
    umask 077
    set -C
    printf 'writ-desktop-fido/1\n%s %s\n' \
      'REVIEWED_USB_VID:REVIEWED_USB_PID' 'OBSERVED_UDEV_ID_PATH' \
      > /etc/writ/desktop-qualification-fido
  )
  ```

  Use lowercase, four-digit hex IDs. The observer matches VID, PID and path
  before reading a HID report descriptor or opening the node. It verifies the
  FIDO usage page, character-device identity and udev policy, then compares
  owner-open, agent-denied and owner-open against the same device. The owner
  and agent do not send authenticator commands through this probe.
- Complete the exclusive `BootstrapSession` workflow above for the service's
  empty ledger. It uses issuer `writ-local`, subject
  `writ-desktop-qualification-canary`, RP ID `localhost` and origin
  `http://localhost:38173`. The live browser probe checks a protected read from
  `/revoke`; bootstrap grants the synthetic subject the Revoker role for this
  read. No revocation or other mutation is needed. The existing development
  browser-suite fixture seeds its own ledger and cannot serve as this bootstrap.
- After the bootstrap and the guest-console interaction path have been
  reviewed, enable the authenticated fixture in the **designated qualification
  guest console** as root.

  ```sh
  (
    umask 077
    set -C
    printf 'writ-desktop-authentication/1\n' > /etc/writ/desktop-qualification-authentication
  )
  ```

  The worker uses the pinned Chromium revision in a fresh profile and submits
  the production page's login form. The operator completes its authenticator
  prompt with the disposable device. Expect a successful protected read with
  the expected subject, no script-visible session cookie, empty script
  storage, one HttpOnly SameSite=Strict cookie in the measured live profile,
  desktop-open and agent-denied observations of its cookie database, and an
  agent HTTP 404 with no session. The report retains status and metadata only.
  The agent-open probes do not read the cookie database. The observer
  inventories cookie-shaped databases and their SQLite sidecars in the
  dedicated synthetic home before and after querying their metadata as
  the human account. It requires the approval cookie in the pinned
  profile and no approval cookie in any other recognized database,
  including the separate bootstrap profile. Changing inventories,
  broken identities, and unrecognized database formats are unverified.
  The root observer
  also binds the live browser executable to the installed revision and exact
  profile argument. It reports the main process's enforced Snap AppArmor
  label, renderer seccomp and no-new-privileges state, and the locations of
  open writable regular-file descriptors and shared writable regular-file
  mappings as browser profile, anonymous memory or outside the profile.
  The root observer checks the mapping's device and inode through the
  guest's `map_files` directory, including mappings whose original browser
  file descriptor has closed. A missing capability or a mapping that changes
  during collection leaves the mapping inventory unverified. The
  `browser_write_snapshot` component requires both inventories from the bound,
  authenticated browser and rejects unverified or off-profile locations.
  The observer resolves each profile path to the same single-linked device and
  inode seen through the descriptor or mapping. It requires an unlinked
  memfd on the guest memfd filesystem for the anonymous-memory category.
  After collection, the fixture rereads the protected enrollment receipt and
  checks the same attempt, boot, browser, device designation, configuration,
  ledger and bootstrap helper as at the start. The component check consumes
  this receipt against the matrix attempt. Both inventories are point-in-time. A guest-side write observer for full confinement needs
  stable process identities for the browser, credential storage provider and
  approval service from before login through termination, complete coverage
  with no lost events, and checks for approval state at actual off-profile
  write destinations. It needs to account for writes through mappings and
  short-lived or unlinked files.

The current guest and stopped-disk verdicts require a separate signed
measurement covering those writes. The file records consecutive object
versions, exact process roots, mutation types, stream bounds and loss counts.
Registration, assertion and the three store-access readbacks must fall in the
real platform session recorded by logind. The provider must write the bound
store during registration. The physical and platform evidence remains open
until the independent event-time instrumentation and the actual trials exist.
[Measurement intake](FAULT-EVIDENCE.md)

The current headless launcher disables QEMU display, serial and monitor
channels and has no USB assignment. Its seed starts the matrix at boot.
The desktop fixture uses Xvfb for headless controls. With the protected
authentication marker, verified enrollment, fresh browser profile and signed
desktop package closure, the authenticated fixture starts rootless Xorg on guest
tty8. It binds the protected Xorg executable to the human PAM session leader
and both X11 socket peers and checks that binding again before shutdown.
Chromium activates the production approval page for the native prompt. The
observer acknowledges the authenticated worker report first, then verifies that
Chromium persisted the protected cookie in the live profile.

The host side still needs a reviewed owner-only graphical console and assignment
of the one designated physical USB key. The guest needs a virtual graphics and
input device for Xorg, plus a pre-matrix enrollment stage in the same boot.
For the first console experiment, use a disposable overlay and only virtual
graphics and input. Confirm that the stock signed Xorg and input packages can
present tty8 to the owner, receive guest-local input, bind both X11 peers to
the human account and restore the prior VT on teardown. Preserve only the
session, executable and teardown results. Destroy the overlay before a
credential trial. Keep guest networking, monitor endpoints, shared directories,
clipboard integration and USB forwarding disabled for this experiment.

The USB enrollment driver deliberately requires a cross-platform authenticator
with USB transport. Platform passkey measurement requires a separate, reviewed
native credential-store procedure, proof of the actual store's ownership and
denial to the agent, and a credential lifecycle compatible with the approved
offline browser. On the exact signed Chromium revision in the networkless
guest, the native `PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable()`
result is a preflight for choosing a real provider. A true result still
requires identifying that provider and its credential store, verifying
human access and agent denial, and completing production user verification
with the same native credential. A browser-managed store must retain the
approved disposable profile between registration and that measurement.
D-045 M5-D13 separately requires real roaming FIDO2 and
platform-passkey runs for M5b. The
`m5/authenticator-trials/README.md` checklist defines those runs. A browser or
guest without a qualifying offline platform authenticator leaves the platform
measurement open.

The fixture stops its units and restores the original guest VT. A bounded
readback requires the original active seat and fixture-account process
inventories, unused fixture VTs, inactive owned units, and absence of the
native X11 and temporary control paths. Export only sanitized observations
after independent cleanup verification. Detach the test key, reset its
disposable credentials, and destroy the trial overlay. Leave the sealed base
and historical evidence intact.

## Disposable graphical-console smoke test

This smoke tests the same rootless Xorg entry point used by the authenticated
fixture. It needs a reviewed, sealed qualification image with the signed
`--desktop-controls` package set, a local synthetic guest owner login, and
no installed browser. Use a separate smoke image if the Chromium image has
already been sealed. There is no cloud-init seed, authenticator, controller,
approval record or publisher credential in this test.

In the **trusted laptop owner terminal**, use the reviewed image and its
recorded SHA-256. QEMU needs GTK support and the listed virtual devices.
Run it as the desktop owner with software acceleration. Keep the sealed
image and operate only on the new overlay.

```sh
(
  set -eu
  umask 077
  base=/absolute/path/to/desk-smoke-sealed.qcow2
  expected_sha=REPLACE_WITH_REVIEWED_IMAGE_SHA256
  printf '%s  %s\n' "$expected_sha" "$base" | sha256sum -c --strict -
  trial=$(mktemp -d /var/tmp/writ-desktop-console.XXXXXX)
  trap 'rm -f -- "$trial/overlay.qcow2"; rmdir -- "$trial"' EXIT
  qemu-img create -f qcow2 -F qcow2 -b "$base" "$trial/overlay.qcow2"
  qemu-system-x86_64 -no-user-config -nodefaults -machine q35,accel=tcg \
    -smp 2 -m 3072 -display gtk,gl=off -device virtio-vga \
    -device virtio-keyboard-pci -device virtio-tablet-pci \
    -nic none -monitor none -serial none -parallel none \
    -drive "file=$trial/overlay.qcow2,if=virtio,format=qcow2" -no-reboot
)
```

In the **QEMU guest's synthetic owner root console on tty1**, run the
following. When tty8 presents the test window, put the pointer inside it
and press Space once. The test reports a matching event without retaining
its event payload.

```sh
cd /opt/writ-ci/guest
/usr/bin/python3 -EBs - <<'PY'
import os
from pathlib import Path
import pwd
import secrets
import subprocess
import time

import desktop_fixture as fixture
from reference_observe import confirm_guest

confirm_guest()
fixture.guard()
assert fixture.VT.read_text().strip() == "tty1"
assert fixture.browser_program() is None
assert not fixture.AUTHENTICATION_MARKER.exists()
account = pwd.getpwnam("writ-human")
uids = (account.pw_uid, pwd.getpwnam("writ-agent").pw_uid)
fixture.unused_terminals({"tty8", "tty9"}, uids)
seats = fixture.seat_owners()
processes = {uid: fixture.desktop_processes(uid) for uid in uids}
role = ("human", account, "tty8", "x11")
unit = fixture.UNIT["human"]
assert fixture.command(fixture.SYSTEMCTL, "show", "--property=LoadState", "--value", unit) == "not-found"
number = 100 + secrets.randbelow(900)
display = f":{number}"
authority = Path(account.pw_dir) / (".writ-fixture-xauth-" + secrets.token_hex(16))
paths = [authority, Path(f"/tmp/.X{number}-lock"), Path(f"/tmp/.X11-unix/X{number}")]
assert all(not os.path.lexists(path) for path in paths)
identity = fixture.interactive_server()
try:
    fixture.start_unit(*role, display=display, authority=authority, interactive=True)
    fixture.command("/usr/bin/chvt", "8")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        pid = fixture.main_pid(unit)
        session = fixture.fixture_session(*role)
        if (session and fixture.seat_owners().get("seat0") == (session, account.pw_uid)
                and fixture.console_display(pid, identity)
                and fixture.owned_display(number, pid, account.pw_uid)):
            break
        time.sleep(0.25)
    else:
        raise SystemExit("no exact console Xorg session")
    result = subprocess.run(
        ["/usr/bin/timeout", "15", "/usr/sbin/runuser", "-u", account.pw_name, "--",
         "/usr/bin/env", "-i", f"DISPLAY={display}", f"XAUTHORITY={authority}",
         "/usr/bin/stdbuf", "-oL", "/usr/bin/xev", "-name", "Writ console smoke", "-event", "keyboard"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=False,
    )
    assert result.returncode in (0, 124) and b"KeyPress event" in result.stdout
    assert fixture.fixture_session(*role) == session and fixture.main_pid(unit) == pid
    assert fixture.console_display(pid, identity) and fixture.owned_display(number, pid, account.pw_uid)
finally:
    try:
        fixture.command("/usr/bin/chvt", "1")
    finally:
        try:
            session = fixture.fixture_session(*role)
            if session is not None:
                fixture.command(fixture.LOGIND, "terminate-session", session)
        finally:
            try:
                fixture.command(fixture.SYSTEMCTL, "stop", unit)
            finally:
                authority.unlink(missing_ok=True)
    fixture.verify_fixture_cleanup("tty1", seats, processes, [role], paths)
print("Verified graphical VT, exact Xorg peers, guest input and cleanup.")
PY
```

Preserve the image and package manifest digests and the sanitized result.
Power off the guest. If the guest stops responding, close only this QEMU
window and wait for QEMU to exit. The laptop shell removes the temporary
overlay. A missing window, input event, exact peer or cleanup proof leaves
the console path unverified. The smoke result does not confer a matrix row.
