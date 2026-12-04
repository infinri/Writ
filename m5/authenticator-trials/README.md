# Real approval authenticators (M5b-09, M5b-10, CO-M4X-02)

**Checklist prepared. Both hardware runs are pending.** D-045 M5-D13 requires owner-performed trials with a roaming FIDO2 key and a platform passkey using disposable state. Existing browser CI covers the production verifier with virtual authentication and simulated user verification. Real-device evidence stays open. [M5 plan](../../docs/implementation/M5-START-PLAN.md#6-task-breakdown-tests-first).

## Prepare the guest

1. Use a fresh, owner-designated Ubuntu 24.04 guest with a clean rollback point, separate guest users for the service, agent, job and human desktop, and a fresh browser profile under the human account. Use a distinct guest from live-host sessions and containment CI. Keep approval on the guest loopback only. Keep the workstation browser, personal profiles, platform accounts and their credentials outside the trial. [Reference provisioning](../reference-vm/PROVISIONING.md).
2. Record the reviewed Writ SHA, image digest, guest/hypervisor and exact browser version. Treat USB passthrough or a platform authenticator as an owner-operated prerequisite. Verify that the intended device is available to the human browser and that the agent cannot reach the desktop, its approval state or the authenticator interface, as required by P-AGENT-DESKTOP. Record the device class and version without serial numbers or personal metadata. No model credential is required for this checklist.
3. Follow the [reference setup and service commands](../reference-vm/README.md#commands). The approval listener is optional and requires `--approval-port`. The example below uses `8844` and the browser origin `http://localhost:8844`. Confirm the service runs with the production `PasskeyVerifier` and the socket is held by systemd. Keep one ledger owner.
4. Prepare a reviewed bootstrap and fixture procedure before enrolling a user. `writ-serviced --init` creates the ledger and snapshot store. The serving listener requires an existing operator for `/enroll`. Use the stopped-ledger maintenance command below with the reviewed operator browser channel. Controlled staging of pending approval and signoff records and real browser and authenticator verification remain required. The virtual-authenticator browser fixture uses a separate test ledger. [Enrollment ceremony](../../docs/implementation/M4-ENROLLMENT-CEREMONY.md#2-bootstrap-the-first-administrator) · [Bootstrap coordinator](../../service/src/bootstrap.rs) · [Browser fixture](../../approval-server/README.md#end-to-end-browser-suite-approvalbrowser-tests).

## First administrator on the stopped ledger

Run `writ-serviced --bootstrap-admin --config /etc/writ/service.json` in the
approved maintenance context for the configured service UID and GID, with
private bidirectional standard input and output and the serving process
stopped. The command acquires the normal owner lock. Send one compact,
newline-terminated JSON document with the fixed subject and explicit links.
Use an empty list when there are no links.

```json
{"contract":"writ-bootstrap-begin/1","subject":"approved-operator","linked_identities":[]}
```

Each link has exactly the string fields `issuer` and `subject`. The command
returns one `writ-bootstrap-browser/1` record. The separately reviewed
operator browser channel delivers its `page` and `script` at the record's
configured `origin`, with its `headers` and the script beside the page at
the relative path `bootstrap.js`.
The page begins WebAuthn on the operator's click and keeps the bounded
registration response in memory. Return the displayed response as one
newline-terminated JSON record to the same maintenance process. The command
checks it with the configured passkey verifier, creates the global operator
and revoker, and returns `writ-bootstrap-result/1` with the decimal audit
sequence encoded as a string. Keep browser records and registration responses
off ordinary logs. Close the input channel to abandon a pending ceremony. If
the maintenance process reports that enrollment committed but acknowledgment
is unavailable, record the known commit and recover its audit evidence. If the
enrollment commit outcome is unknown, reconcile the stopped ledger before any
retry. Both conditions use a failure exit status and distinct diagnostics.

In the same approved maintenance context with the service stopped, run
`writ-serviced --bootstrap-status --config /etc/writ/service.json` and provide
one bounded, newline-terminated JSON request on private standard input:

```json
{"contract":"writ-bootstrap-status/1","subject":"approved-operator"}
```

The command takes the issuer from the configured approval channel and
acquires the normal exclusive ledger lock without advancing the owner epoch. A
`writ-bootstrap-status-result/1` record contains a digest of the exact input
line excluding its newline, and the committed bootstrap audit sequence as
a decimal string or null. A matching sequence establishes historical
enrollment for that subject. A null result means there was no matching
bootstrap audit record. Check the expected ledger and subject before any
retry. This readback supplies no authorization and reports no existing
passkey material or current role state.

The [candidate asset delivery helper](bootstrap_delivery.py) consumes that
single browser bundle on private standard input. It binds IPv4 loopback on the
exact configured port, prints a private, short-lived URL and serves only the
page and script. The operator enters the full URL in the isolated browser's
address bar. The server accepts only the exact Host and the browser's expected
Fetch Metadata for a direct navigation and a same-origin script request.
The response to the WebAuthn ceremony still travels over the private
maintenance channel. Close the delivery helper after the page is loaded, or
let its 120-second lifetime expire. The helper requires its own review on
the isolated desktop and the approved maintenance port must already be
available. If the helper reports that the approval port is held, close the private
maintenance input to abandon the pending ceremony and use the approved port
release procedure before retrying. The helper leaves socket units and the held
port under their existing ownership.

Use synthetic subjects and tenant/project scopes. Stage separate pending request IDs for approve, deny, and each refusal, a promotion with a pending signoff, a second scope, and an unaffected operator credential for revocation. The service owns the ledger during the trial. Use an approved readback to verify outcomes and relevant event provenance. The production listener exposes scoped views, so a separate trusted readback is needed wherever the ledger outcome cannot be verified in the browser. The trusted maintenance API `TrialReadback` opens the stopped ledger under its
normal exclusive owner lock and compares the expected tenant, project and
displayed-context digest. It returns the bound approval status or signoff
expiry, consumption and revocation flags. Ownership acquisition advances
the owner epoch, so complete readback before sealing the immutable export.
In a designated disposable guest, the trusted operator can run
`writ-serviced --trial-readback --config /etc/writ/service.json` under the
configured service identity with no supplementary groups, while the
service is stopped. Supply a reviewed JSON document of at most 4096 bytes
on standard input, then close it. Use the exact displayed-context
fingerprint and keep the request in the private trial evidence.

```json
{
  "contract": "writ-trial-readback/1",
  "kind": "approval",
  "tenant": "trial-tenant",
  "project": "trial-project",
  "id": "trial-approval",
  "fingerprint": "sha256:0000000000000000000000000000000000000000000000000000000000000000"
}
```

Set `kind` to `signoff` for signoff readback. A successful execution emits
`writ-trial-readback-result/1` with a SHA-256 digest of the exact input and
an `outcome`. For approvals the outcome is the stored status. For signoffs
it contains `expires_at`, `consumed` and `revoked`. A missing or mismatched
record produces a null outcome. Malformed input or unavailable ownership
exits unsuccessfully. Verify the request digest before recording results.
The command opens no browser or host socket.
The [offline readback verifier](verify_readback.py) checks either maintenance
result against a private file holding the exact bytes sent to the service.
Supply the captured service result on standard input after the maintenance
command has exited successfully.

```bash
python3 -B m5/authenticator-trials/verify_readback.py "$private_request" < "$private_result"
```

Preserve the single terminating newline on a bootstrap status request. The
bootstrap service excludes that newline from its digest. Trial readback
includes the complete request file, including any trailing newline. The
verifier exits 2 without a result if the request binding or returned record is
invalid. A matching null result records absence for that exact request.
Retain the private request and result with the reviewed ledger and attempt
identity. The digest check assumes the result came from the authorized
maintenance command through the private channel.

## Conventional installed bootstrap rehearsal

Build `writ-serviced` from locked workspace inputs. Run the rehearsal with a
local Chromium executable under a disposable non-root account with the exact
service UID and GID and no extra groups. The rehearsal configures a temporary
installation using the current account and puts the browser in a fresh profile.

```bash
python3 -B m5/authenticator-trials/rehearse_bootstrap.py \
  "$locked_build/writ-serviced" "$chromium"
```

The rehearsal uses the copied service executable to initialize the SQLite
ledger, proves the subject has no enrollment before and after an abandoned
ceremony, and delivers a fresh ceremony over the private loopback helper. A
local CDP pipe supplies a virtual authenticator with simulated user verification.
The rehearsal checks the committed audit sequence using the separate readback
command and verifier. It uses stopped-ledger commands throughout. Hardware
verification and the designated guest remain part of the real device trials.

## Listener and host boundary

From within the designated guest, with the service running and the configured port set, check live addresses and status codes without cookies, response bodies or raw browser logs.

```bash
set -euo pipefail
port=8844
ss -ltn "sport = :$port"
origin="http://localhost:$port"
good_status=$(curl --noproxy '*' --max-time 5 --silent --show-error --output /dev/null --write-out '%{http_code}' \
  --resolve "localhost:$port:127.0.0.1" "$origin/")
test "$good_status" = 200
wrong_host_status=$(curl --noproxy '*' --max-time 5 --silent --show-error --output /dev/null --write-out '%{http_code}' \
  "http://127.0.0.1:$port/")
test "$wrong_host_status" = 421
wrong_origin_status=$(curl --noproxy '*' --max-time 5 --silent --show-error --output /dev/null --write-out '%{http_code}' \
  --resolve "localhost:$port:127.0.0.1" --header "Origin: http://localhost:8845" "$origin/")
test "$wrong_origin_status" = 403
printf 'expected origin %s, wrong Host %s, wrong Origin %s\n' "$good_status" "$wrong_host_status" "$wrong_origin_status"
```

- The sole listening address must be `127.0.0.1:<port>`. From a separate isolated machine or guest, confirm the Writ port is unreachable on the trial guest's non-loopback IP, with no port forwarding configured. Record which host or network control accounts for the observation.
- Stop the service and verify systemd retains the loopback socket, then restart and verify the address remains the same. Record the approved agent/desktop isolation observations from the full M5a checklist. A closed host boundary check alone does not establish device authentication. [M5a gate checklist](../../docs/implementation/M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open).

## Owner actions for each real device

Start from a fresh disposable profile and ledger for each device class. For mutations, compare the page's displayed subject, operation, scope and fingerprint with the staged case, complete a fresh user-verified assertion, and record both UI and trusted stored outcome.

| ID | Owner action | Evidence required |
|---|---|---|
| RA-01 | Enroll a new disposable subject through the operator's `/enroll` flow. Confirm registration start with the operator's key, create the new credential on the device under test, then confirm enrollment with the operator's key. | Both operator ceremonies and the subject's registration complete, and the active credential is scoped to the intended subject. |
| RA-02 | Sign in on `/` with the enrolled device and open the staged `/request/<id>`. Then use a clean browser context and a different-scope request to check refusal. | Read session can read only the allowed scope. Both refused reads show the generic not-found page and disclose no target context. |
| RA-03 | Approve the first disposable request. | Correct request is approved after fresh user verification. The read session alone leaves the request pending. |
| RA-04 | Deny a different disposable request. | Correct request is denied. No approval grant is issued for it. |
| RA-05 | Use a separately scoped signoff authority to sign the staged `/signoff/<id>`. Compare the displayed and stored context and effective expiry. | Stored signoff matches the displayed context and expiry, with a fresh assertion under the signoff authority. |
| RA-06 | Cancel or decline user verification on a fresh request. If an owner-approved physical authenticator can assert without UV, record that case too. | No approval or grant. Distinguish no assertion sent from observed verifier refusal of a non-UV assertion. Leave the verifier case open if the real browser or hardware cannot deliver it. |
| RA-07 | Check wrong HTTP Host and Origin as above. From an alternate disposable browser origin, confirm the approval operation cannot complete for the production RP configuration. | Refusal source is recorded. An origin rejected by the browser or HTTP guard leaves the separate WebAuthn verifier-origin case open unless an approved test actually reaches the verifier. |
| RA-08 | With a read session open, make the enrolled credential unavailable to the user. Disconnect the roaming key or make the disposable platform authenticator unavailable, then try a fresh ceremony. Revoke the credential separately through `/revoke` using an authorized revoker and fresh UV. | Physical removal or unavailability prevents the fresh assertion. After server-side revocation, the open read session and new login are refused and the credential's revocation is recorded. |
| RA-09 | Repeat the authorized read with an unaffected credential and record cleanup. | The independent credential remains functional. Guest profile, disposable credentials and trial disk are removed after evidence export. |

A device, software integration or UI that cannot complete a row leaves that row blocked or inconclusive. Record the boundary that prevented it and the remaining owner or engineering action. Keep real device evidence distinct from the existing virtual browser suite. Use the [evidence template](EVIDENCE.md) and add the sanitized record to TEST-EVIDENCE when the named owner has run it.
