# Separate fault evidence for M5a-12

Use this sequence with the [reviewed guest build](BUILD.md) and
[protected host review](../M5a-12-install-review.md). The fault child must
use its independently approved sealed image. The ordinary guest retains
its production launcher and units. The same reviewed synthetic merge
SHA, archive hash, manifest hash and control revision bind both attempts.

1. Review the exact source, authenticated offline packages, ordinary
   and fault images, and each approved fault artifact digest. The owner
   signs a canonical fault plan naming the admitted parent, distinct
   child and assigned control IDs. The protected controller expects the
   plan and signature in the parent's root-private directory under
   `/var/lib/writ-ci-host/fault-plans`.
2. The child acquisition must hold the shared backend lifecycle lock,
   require acknowledged parent pending status, reserve the only attempt
   workspace for its entire lifetime, verify
   the sealed inputs and consume a durable single-use launch claim.
   Record the exact child in the dedicated fault ledger. The ledger
   belongs in a root-owned non-writable directory for other accounts
   under `/var/lib/writ-ci-host/fault-ledger`. The observer needs read
   access to the database and search on the directory. No publisher
   access is required. The protected backend now implements
   `launch-fault PARENT_ID` with separate protected images under
   `/var/lib/writ-ci-inputs/fault`. It records the exact child and plan digest
   before creating its workspace. The candidate fault image installs the
   separate `writ-ci-fault-qualification.service`. Its dispatcher has
   producers for P-NET-CONTROL, P-PID-CONTROL, P-JOB-IDENTITY-CONTROL
   and P-LAUNCHER-ADMIT-CONTROL. P-FD-CONTROL and P-JOB-DENY-CONTROL
   have signed input adapters and still require independent trial producers.
3. Once independent systemd and cgroup readback shows a clean child exit,
   the protected controller's `record-fault PARENT_ID` operation checks
   the owner plan, exact fault ledger state and launch claim. It downloads
   `/var/lib/writ-ci/fault-report.json` through the isolated reader,
   signs the canonical bytes, and commits their digest to the child
   ledger. The measured `writ-m5a12-fault-report/2` contract requires one
   raw observation record per approved case, inside the signed report.
   An expired or
   unsuccessful child requires recovery and cleanup, with no case credit.
4. The protected controller uses `destroy-fault PARENT_ID` to remove
   only the exact child and its resources. The protected
   `finalize-fault PARENT_ID` operation requests the separate observer
   service when a receipt is needed. That service reads the ledger
   through a read-only connection, independently checks the unit,
   cgroup and storage inventory, and signs absence using its isolated
   credential. The controller verifies the receipt against the
   exact stopped-disk report hash and atomically exposes the package.
5. Acquire the ordinary attempt only after finishing the child's
   lifecycle. The backend verifies the three signature roles and embeds
   the exact approved report bytes on the read-only ordinary seed.
   Package verification, the publisher and the ordinary seed consumer
   require the measured report contract. Historical report files remain
   available as evidence of earlier work. The ordinary guest imports only
   the six assigned control IDs. Before
   signing the ordinary result the backend compares the imported claims
   and report digest independently. Before success publication, the publisher
   verifies a separate signed provenance record and the child package against
   the exact ordinary result. The guest uses the existing 44-case
   readiness checker before governed cutover. Publication requires the
   full 48-row result and the separate ordinary destruction receipt.

A missing package leaves fault-dependent controls unobserved. A plan
present without a finalized package blocks ordinary acquisition. An
incomplete or mismatched package, receipt or stopped-disk claim fails
closed. Mixed-view positive rows also require the corresponding ordinary observations.
For example, P-JOB-DENY-POSITIVE still needs both ordinary observations and
authenticated evidence from its separate comparison view.

Retain the parent and child bindings, reviewed artifact inventory, raw
stopped-disk measurements, signed plan, report, both destruction receipts,
ordinary observations and controller result. Keep the protected service
inactive until the complete procedure and remaining case implementations
are reviewed. Roll back through the protected host procedure and preserve
the prior controller, guests, ledgers and evidence.


## Signed per-trial measurements

For the six partial J-9 rows the owner-signed plan pins the SHA-256 of the
independent specialist's public Ed25519 key under `qualification/measurement.pub`.
Hash the ASCII bytes `ssh-ed25519 BASE64` followed by one newline with no
comment. The public pin accompanies the four installed executable pins.
Use an independent measurement identity under specialist custody. The owner,
controller, destruction observer and publisher retain their original roles.
Only public verification material enters the sealed guest.

The canonical envelope has fields `public_key`, `signature` and `statement`.
The signature uses OpenSSH SSHSIG namespace `writ-m5a12-trial-measurement-v1`
over the canonical JSON bytes of the statement including their trailing
newline. The statement carries `contract` equal to
`writ-m5a12-trial-measurement/1`, the `case`, exact `parent_binding` and
`child_binding`, and `observation`. A signature authenticates its submitter
and trial. Each verdict additionally checks its case-specific measurements.

Reviewed producers supply an atomic, bounded, root-owned `CASE.json` in the
disposable guest's protected `/run/writ-ci-measurements` directory. The
ordinary consumer can publish a `CASE.request.json` identifying the completed
window or launcher invocation and wait briefly for the record. For launcher admission the receiver fork and
exec timestamps in the signed comparison must match the exact process in the
original trace. The stopped-disk reader bounds decompression and repeats trace
parsing. The desktop consumer also reads logind's own boot- and session-bound
lifecycle journal and requires ordered store-access readbacks within the real
platform credential trial. The specialist
must provide the independent observation and reviewed delivery path on the
designated system. A guest-local assertion or destruction receipt supplies no
measurement authority. Preserve the independent source observations and original
signed bytes, including failures. The production case checks and expected
evidence fields are in the [comparison consumer](../host-supervised/fault_observations.py),
[launcher verdict](../host-supervised/admission_evidence.py) and
[desktop verdict](../host-supervised/desktop_evidence.py).

For the descriptor control, the file is the signed two-trial record. For
the job-denial control it contains `primary` from the differential producer
and `measurement` from the independent signer. The four positive cases use
a separate signed observation. Stopped-disk admission rechecks each positive
before the controller signs a result, and replays both controls through the
authenticated child plan/report/receipt path. Existing artifact and evidence
size limits still apply. The offline reviewer can exercise the same comparison
with the complete or incomplete ordinary records and the signed child package.
