# Host listener identity for M5b

Status is proposed for owner disposition after the pinned deployment observation.

## Worker startup evidence

The recovered December 3 archive matched the owner-verified digest and all
nine inner records passed their checksums. The deployment and build records
identify the same source, and the build record's installed binary digest
matches the installed artifact manifest. The installed check passed for the
binary, configuration, worker fragment and all three recorded socket files.
Rendering the worker fragment from the identified source installer with its
default host and admin socket list reproduced the recorded installed worker
fragment digest. The fragment sets `RestrictSUIDSGID=yes` and
`NoNewPrivileges=yes`. The recorded unit state lists an empty `DropInPaths`
and `SystemCallFilter=~`.

On the recorded x86-64 Linux 6.8 guest, the journal shows five worker
processes failing at the root key-directory open with errno 38 and exit
status 1, followed by the host socket hitting the service start limit.
The separate preflight records a successful root `openat2` call under the
service account outside the worker unit. That record gives no control
timestamp or syscall flags. The worker loads keys with descriptor-relative
`openat2` traversal and fails closed before accepting requests if that
open fails.

The November 21 launcher investigation identified a dedicated
`RestrictSUIDSGID` seccomp rule in systemd 255 that returns errno 38 for
`openat2`, independently of the explicit syscall filter. The worker records
are consistent with that mechanism. They omit the exact December 3 systemd
package build and invocation IDs needed to bind the implementation and
applied restrictions to the failed processes. The owner confirmed the archive
contains all nine retained records located for this attempt and that no
additional package build or invocation-scoped restriction record has been
independently established. Causal attribution remains unverified and is
reserved for authorized independent specialist review. The owner directed
preservation of the historical guest and existing restrictions and declined
repeat evidence collection. Any correction requires review of equivalent
set-ID enforcement and must preserve constrained filesystem resolution and
the other worker restrictions.

J-2 and J-8 remain open. The failed attempt ended before the first peer
sample and no observation restart was issued. Resume the pinned observation
below after verified worker readiness on the approved disposable deployment.
Bind both samples and the worker-only restart to that deployment.

[Worker installer](../../m5/reference-vm/service-install.sh) ·
[Historical launcher audit](../../m5/reference-vm/LAUNCHER-PATH-AUDIT.md)

## Listener identity requirements

J-2 requires a concrete non-root service UID from trusted installation
configuration. A hook, CLI or shim must verify that UID through
`SO_PEERCRED` before it sends a request. J-8 selects a systemd-held
listener across restarts and the prepared unit uses `Accept=no`.
`SocketUser=writ` changes socket inode ownership. The socket inode and
the peer credentials are separate kernel observations.

A disposable local Unix-socket check from the previous integration cycle
recorded listener UID 0, inode UID 65533, and connected client peer UID 0.
That check exercised ordinary Unix socket behavior. The pinned systemd
deployment still requires an independent owner observation of the listener
identity before and after acceptance and across a normal service restart.
Report the kernel, systemd and unit identities, the socket inode ownership
and mode, and the connected peer UID. Use a read-only credential observation
with no operation payload.

If the pinned observation reproduces this mismatch, the owner must decide
who holds the listener across restarts and how clients authenticate it.
The preferred direction for review is a dedicated socket owner running with
the approved non-root UID that creates the listener and retains it across
worker restarts. The design must account for supervisor and worker identity,
filesystem publication in the approved path, descriptor transfer and
validation, shutdown refusal, and socket continuity. It must preserve
server-side client UID admission and the current scope and key boundaries.
Choosing it requires an explicit J-8 deployment decision and review of
which process may create, retain and pass the listening descriptor.

A different decision could keep the current system instance as listener
owner and adopt a new authenticated service-identity mechanism. That
changes J-2 and requires a reviewed binding to the service behind the
listener before any operation bytes are disclosed. Socket ownership by
itself leaves the mechanism incomplete.

The reusable service client readback accepts a connected Unix socket and
the trusted configured service UID. It authenticates the peer, sends only
the original idempotency key, and decodes the closed receipt-status states
under one deadline. Asset and endpoint selection remain installation
responsibilities. Unavailable or absent status supplies no retry authority.

[Interfaces](M5-INTERFACES.md) ·
[Prepared socket unit](../../m5/reference-vm/service/writ-host.socket)

## Pinned observation procedure

Use the designated VM and existing approved deployment. The observer reads
the kernel, systemd, and installed-unit metadata, connects once as the
admitted agent, reads `SO_PEERCRED`, and half-closes the write direction
without sending a frame. It waits for EOF and reads `SO_PEERCRED` again on
the same connection. A returned application byte, deadline, or change to the
unit or socket during capture makes the sample unusable. The first reading
is at connect time. A worker can accept before that reading, and EOF
includes the worker's admission and close paths, so the sample does not
establish their ordering or prove application-level admission.

1. Use the reviewed source SHA, immutable VM image digest and installation
   artifact manifest. In the private observation record, bind those pins
   and the attempt ID to the hash of the reviewed observer, exact installed
   service binary, config and rendered active unit fragments. Record the
   expected service UID, agent UID and endpoint group from reviewed
   installation inputs. Keep configuration contents and credentials out of
   the observation. Abort on an unexpected drop-in or mismatch with the
   approved artifacts. The observer refuses units awaiting a daemon reload.
2. Once the socket and worker are active and the designated VM is quiescent,
   run the observer as the configured agent user. The shell variables below
   refer to the operator's approved values. Keep the output in the private
   observation record.

   ```bash
   runuser -u "$agent_user" -- python3 -I "$reviewed_observer" \
     --agent-uid "$agent_uid" --service-uid "$service_uid" --socket-gid "$socket_gid" \
     --socket-sha256 "$socket_sha256" --service-sha256 "$service_sha256"
   ```

3. At the owner-operated restart boundary, restart only `writ.service`
   through the approved normal restart procedure, leaving
   `writ-host.socket` active. Record the restart result. After the new
   service invocation has settled, run the same observer again.
4. Verify both samples match the approved source, image, environment,
   fragment digests, endpoint group and agent identity. Require the same
   boot ID, same socket unit invocation and monotonic activation timestamp,
   same endpoint device, inode, ownership and mode, and a different
   worker invocation ID. Compare the two connected peer UIDs to the
   configured service UID. A stable mismatch corroborates the dependency.
   Any drift, missing sample or unexpected service state leaves the
   observation inconclusive. Preserve both raw samples privately and record
   only the reviewed disposition in the project evidence.

[Read-only observer](../../m5/reference-vm/observe-host-peer.py)

## Owner observation inputs

The reviewed observer and installation sources are available at
`15205bf20fbe59e1fcef9079945a214981af28dd`. Verify these bytes against the
owner-approved source artifact before using the procedure. A later reviewed
source may carry the same inputs. Bind the actual deployed source to the
private observation record.

| Source input | SHA-256 |
| --- | --- |
| `m5/reference-vm/observe-host-peer.py` | `a33ab367b2503951968d2a49fd4e02846d5ecaa42f318255ef8035a5d1a311bd` |
| `m5/reference-vm/service/writ-host.socket` | `ed74fec670889eea52b3c351bd858285cdd87061c5d4648467f20068eac9c77d` |
| `m5/reference-vm/service-install.sh` | `890f1237823ab00d58830630ec64fbdc63b20af146f89066a19d1a462ce30abe` |

Provide the designated guest and immutable image digest, reviewed installation
attempt ID and artifact manifest, and the named operator who can perform one
normal worker restart. From the manifest, take the installed
`/usr/local/libexec/writ/writ-serviced`, `/etc/writ/service.json` and active
`writ.service` fragment digests. The installer renders the worker unit with
deployment values, so its digest comes from the reviewed installed artifact.
The installer copies the host socket fragment verbatim. Require its installed
digest to agree with both the source and the reviewed manifest. Check installed
digests against that manifest before collecting the first sample and after
collecting the second. The service installer records these paths in its private
installation hash evidence.

Resolve `agent_user`, `agent_uid`, `service_uid` and `socket_gid` from the
reviewed deployment identity record, then verify those numeric identities on
the guest. The endpoint group is the configured `writ-agents` group. Use the
same reviewed observer bytes, expected unit digests and identities for both
samples. Keep the manifest, raw samples and config digest private with the
restart result and exact source and image pins. Report only the reviewed
classification and its evidence reference for architectural disposition.

On the designated VM, use the following in the approved root operator
session. Set `reviewed_observer` to the approved readable observer file,
`evidence_dir` to a new private directory, and the identities and digests
to values from the reviewed deployment records above. Set
`binary_sha256` and `config_sha256` from the installed artifact manifest,
and `agent_user` and `service_user` to the recorded account names.

```bash
set -euo pipefail
umask 077
mkdir -m 0700 "$evidence_dir"
test "$(id -u "$agent_user")" = "$agent_uid"
test "$(id -u "$service_user")" = "$service_uid"
test "$(getent group writ-agents | cut -d: -f3)" = "$socket_gid"
test "$socket_sha256" = ed74fec670889eea52b3c351bd858285cdd87061c5d4648467f20068eac9c77d

verify_installed() {
  sha256sum --check --status <<EOF
a33ab367b2503951968d2a49fd4e02846d5ecaa42f318255ef8035a5d1a311bd  $reviewed_observer
$binary_sha256  /usr/local/libexec/writ/writ-serviced
$config_sha256  /etc/writ/service.json
EOF
}

observe_peer() {
  runuser -u "$agent_user" -- python3 -I "$reviewed_observer" \
    --agent-uid "$agent_uid" --service-uid "$service_uid" --socket-gid "$socket_gid" \
    --socket-sha256 "$socket_sha256" --service-sha256 "$service_sha256"
}

verify_installed
observe_peer > "$evidence_dir/before.json"
# Owner restart boundary. Run the approved worker-only restart here.
if systemctl restart writ.service > "$evidence_dir/restart.log" 2>&1; then
  printf 'worker restart completed\n' >> "$evidence_dir/restart.log"
else
  printf 'worker restart failed\n' >> "$evidence_dir/restart.log"
  exit 1
fi
# After the new worker settles, collect the second read-only sample.
observe_peer > "$evidence_dir/after.json"
verify_installed
```

Record the restart result in the private observation record. Compare the
samples using the criteria in step 4, then bring the classification and its
private evidence reference to the J-2 and J-8 architecture review.

## Dedicated owner candidate review

The proposed listener owner would create and retain only the host-ingress
listener under the trusted, non-root J-2 UID. The worker would receive only
the named descriptor through a separately reviewed local handoff and would
check socket type, listening state, address and published inode metadata
before starting its acceptor. The existing worker-side client UID admission
continues before processing frames. The owner needs a narrowly scoped
publication path and worker handoff authority. The design must keep ledger,
approval and broker key access with the worker. Sharing the worker UID
requires an independently reviewed restriction on the owner's filesystem and
process access because Unix ownership alone would grant the owner access to
worker data. A distinct listener UID would require explicit review of its
binding to the trusted J-2 client setting and the verified worker handoff.
Review both identities and the descriptor channel before selecting the design.

The handoff must cover graceful drain, service stop, normal worker restart
with unchanged listener identity, owner failure, descriptor validation
failures, and rollback. During a stop, define how clients reach the bounded
refusal path or fail closed without operation bytes reaching a different
listener. Any owner restart or socket replacement is a separate failure
case from an ordinary worker restart. J-2 and J-8 require owner disposition
after the pinned observation and final architecture review.
