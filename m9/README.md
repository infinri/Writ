# M9 offline operations fixtures

Run `python3 -B -m unittest discover -s m9` from the workspace root.

The backup fixture inventories three synthetic authoritative byte streams
covering ledger, snapshots and audit. Canonical manifest bytes bind exact
tenant and project scope, source revision, backup generation, schema epoch,
and each stream's size and digest. Restore planning compares the manifest
with an independently supplied expected digest and exact identity, verifies
the stream bytes, and checks target schema compatibility. The derived
catalog index is rebuilt separately.

The fixture produces a restore plan without touching files or services. Its
summary supplies a shared CLI and Control Center view that reports verified
manifest integrity and the restore checks still due.
The operational integration must supply authenticated manifest provenance,
coordinated store snapshots, encryption, audit continuity verification,
and operator authorization for actual restore.

The framework-neutral retention planner consumes verified fixture backup
generations within one scope. It retains the configured newest generations
and exact recovery pins, and produces a digest bound to the complete
inventory, scope, retention setting and pins. The shared API and CLI
projection reports counts. Applying the plan requires an authoritative
inventory and confirmation of the same inputs within the eventual storage
operation under the management service's authority.

## Installation, updates and rollback

The synthetic release manifest binds the source revision, release generation,
package bytes and supported store schema epochs. An update uses the exact
pre-update backup and checks that both runtimes support the expanded schema.
The planner emits a deterministic sequence for either a fresh installation or
an update.

Recovery requires a checkpoint for the exact plan and matching observations
of scope, active release, staged release and store schema. Interrupted
updates preserve durable stores and may plan to return to the compatible
previous runtime. A mismatched checkpoint requires reconciliation before a
recovery plan can be produced. The fixture leaves activation, store migration,
and interruption drills to the operator and the supported environment.

## Configuration and management views

`operations_fixture.py` accepts a closed UTF-8 JSON configuration using
`writ-m9-local-config-fixture/1`. Managed store and backup directories are
distinct relative directory names. The parser refuses inconsistent names,
nested store/backup directories, duplicate fields and invalid retention.
It describes directory intent for a synthetic local fixture. The live
installer must still verify the managed root, ownership and filesystem
resolution.

`writ-m9-operations-view-fixture/1` provides the same status values and ordered
audit projection to CLI JSON and structured API consumers. Each view emits
only enumerated statuses and audit operation codes with sequence numbers.
The caller supplies the scoped audit projection. The paged CLI and API view
uses the same event projection and emits at most 64 events per page. A
continuation is bound to the exact projected snapshot and last sequence. If
the snapshot changes, restart from the first page. Production scope and
authorization belong to the authenticated management service. The projection
remains distinct from durable audit records. Conflicting recovery observations produce a
reconciliation-required state. [UI technology ADR draft](UI-TECHNOLOGY-ADR.md)

The restore workflow binds preview and stage verification to an exact managed
destination, backup and schema. Staging re-verifies read-back bytes. A
synthetic report must match the plan and affirm store consistency and audit
continuity to reach operator review. Recovery checks the presence and
binding of staged inventory and preserves the staged backup on retry.
`restore_recovery_from_readback` compares the observed destination and
verifies the newly read manifest and authoritative file bytes before
preserving a previously staged or reviewed backup. Changed bytes, a
different destination or inconsistent staging presence require reconciliation.

`durable_restore.stage_backup` publishes a verified preview to a caller-owned
offline staging path on Linux. It commits the exact preview binding, manifest
and backup streams together in a private SQLite file and publishes the
committed file exclusively. The staged phase requires exact readback and a
successful directory sync. An exact concurrent retry returns the same staged
phase. A divergent or unreadable existing file requires reconciliation.

After an interrupted reply, `recover_staged_restore` takes the independently
retained preview and reads the staged file without requiring the original
streams. It returns the staged phase after exact verification and directory
sync, or returns no result if publication did not occur. Use
`read_staged_backup` to supply freshly verified bytes to the consistency and
audit-continuity checks. The deployment boundary selects and protects the
staging path and supplies the trusted destination and audit evidence.

`verify_staged_sqlite` runs SQLite integrity and foreign-key checks against
the exact staged ledger and snapshot bytes in isolated in-memory connections.
The offline check needs Python's SQLite deserialization support and supplies
the physical consistency result for the review workflow. Self-contained
WAL-mode backup images are supported by adapting their header only in the
private validation copy. The producer must capture complete committed
snapshots including any changes still in the source WAL. Audit continuity,
ledger-specific semantics, authenticated provenance, and live restore
authorization remain separate checks.

`capture_backup` takes a coordinator context that yields the exact backup
identity, both SQLite paths and the matching audit cut. It uses SQLite's
backup API for each image while the context holds the common generation,
and returns the manifest and member bytes after context exit. The context
provider owns writer coordination and must raise if it loses the lease
before capture completes. The offline test verifies committed data still
in each WAL, a substituted generation and a lost coordinator lease.

`durable_backup.capture_durable_backup` publishes that coordinated capture as
a deterministic uncompressed archive. The archive contains the canonical
manifest, the two complete SQLite images and the audit cut. It uses the
configured payload cap, private permissions and exclusive publication.
The payload cap includes the audit cut and both logical SQLite images.
Capture checks the logical page count on the pinned source before allocating
the in-memory copy.
Exact retries confirm the existing archive and preserve its inode. The
caller owns the private destination directory and its ancestors.

For acknowledgement recovery, use `capture_backup`, retain its manifest
digest and identity independently, then pass both to
`durable_backup.publish_backup`. Publication syncs the archive and its
destination directory. If the outcome is uncertain, `recover_backup`
reopens the exact archive under the retained binding. It verifies the
effective owner, private mode and all member bytes, then syncs the file
and directory before returning the backup and restore plan. The result
can feed the existing restore preview. Encryption, authenticated
provenance, live coordinator binding and restore authorization remain
deployment requirements.
If capture and publication happen in one call and sync fails after
verification, `BackupPublicationUncertain.plan` carries the exact identity
and manifest digest for readback.

For publication confirmation and the shared CLI and API status check,
`verify_backup` hashes archive members in 256 KiB chunks and reconstructs
the exact canonical manifest before syncing the archive and directory.
Restore continues to use `recover_backup` when it needs member bytes.
On a 16,810,953-byte local archive with two disposable SQLite images,
two streamed checks took 54.24 ms each and peaked at 0.63 MiB of tracked
Python allocations. Two materialized readbacks took 65.17 and 72.07 ms
and peaked at 16.16 MiB. These allocations are Python allocator
measurements from `tracemalloc`.

`review_staged_restore` rechecks the staged destination and exact backup
bytes, runs the physical SQLite checks, and records the plan binding and
independent audit evidence digest in the staging file. Concurrent retries
with the same evidence return the same review-ready phase. Use the separately
retained `AuditReview` and observed destination with `recover_staged_review`
after an interrupted reply. Readback confirms the receipt and exact staged
bytes in one read-only transaction. A staged file from before this change
can acquire its first receipt against those same inputs. The caller verifies
the provenance and meaning of the audit evidence before supplying it. Actual
restore still requires authorized operator review.

`restore_preview.py` projects the restore workflow to a shared status view and
renders the static HTML candidate for the [proposed ADR](UI-TECHNOLOGY-ADR.md).
The view exercises current, stale and unavailable states and publishes
enumerated statuses only. Offline tests cover parity between the projection
and HTML, a main landmark, status text, and absence of private input and asset
dependencies. The three runnable prototypes and the first browser comparison
are documented in the [UI technology ADR](UI-TECHNOLOGY-ADR.md).

## Offline configuration check

On the Linux offline profile, validate one configuration file with the same
bounded parser as the management fixture.

```sh
python3 -B m9/check_config.py path/to/local-config.json
```

The command accepts a regular file up to 8,192 bytes and emits one
`writ-m9-config-check-fixture/1` record. Exit 0 means the configuration
passed validation. Exit 1 includes a stable diagnostic code. Output contains
neither the source filename nor configuration values. A final symlink or a
special file is refused. Deployment still needs the installer to resolve and
verify the configured managed directories with production ownership and
permissions.

For the offline hybrid shell, select the same configuration file at startup.

```sh
python3 -B m9/ui_comparison.py hybrid --config path/to/local-config.json
```

Open `http://127.0.0.1:8090/configuration` for the configuration status.
Both configuration routes require the listener's exact loopback authority.
`/api/configuration` returns the same JSON bytes as `check_config.py`. Every
check reads the startup-selected path again. The check refuses a symlink at
the final path component. Keep the path's ancestors under operator control.
The UI displays a redacted status and diagnostic code. The server returns
the complete page so its recheck
link also works with browser scripts disabled. The route is disabled without
`--config`. Production deployment uses the approved authenticated
management boundary and still requires installer verification of the
configured directories.

## Offline backup verification

Read back a durable archive against the identity and digest retained
independently when the coordinator published it.

```sh
python3 -B m9/check_backup.py backup.zip backup-binding.json
python3 -B m9/ui_comparison.py hybrid --backup backup.zip backup-binding.json
```

The binding is a private, operator-owned regular file with contract
`writ-m9-backup-binding/1`. It contains `identity` with the exact
`tenant`, `project`, `source_revision`, `generation`, and `schema_epoch`,
plus `manifest_sha256`, `target_schema_epoch`, and `max_payload_bytes`.
Retain this binding separately from the archive and keep the file and archive
paths under operator control. The browser listener loads the binding once
before serving any request.

Open `http://127.0.0.1:8090/backup` for the verification result. The page
renders a complete result and a native recheck link. The corresponding
`/api/backup` returns the same redacted report as the CLI. An unconfigured
listener omits both routes. Browser requests cannot select a backup or
change the independently retained binding. Verification reports a missing
archive, conflicting bytes or metadata, unreadable storage, or uncertain
durability. It reads the bounded archive and confirms durability without
activating a restore. Store consistency, independent audit continuity,
and authenticated operational integration are still required.

The earlier offline hybrid archive contained 11 files totaling 58,960
uncompressed bytes and occupied 20,605 bytes for the `release-1` fixture.
A fresh installed-archive rehearsal on Chromium 156.0.8078.79 verified the
heading, status text and recheck link in the browser accessibility tree.
Keyboard navigation reached recheck, updated a verified status after removal
of the archive, and returned focus to the heading. With script execution
disabled, the same keyboard action used the native recheck URL. Supported screen-reader trials remain outstanding.

Run the installed hybrid pages against the authenticated npm axe-core 4.11.0
archive with `python3 -B m9/check_accessibility.py axe-core-4.11.0.tgz
--integrity <independently-retained-dist.integrity>` (one command). The audit
records the exact installed package, browser, passed rules, incomplete rules
and violation targets for fourteen states across install, audit, restore, configuration,
backup, restore staging and the operations overview in both light and dark themes. A detected
violation exits nonzero. Incomplete rules need manual evaluation. The audit
runner is development tooling and adds no asset to the installed UI.

The December 7 installed-package run found serious link contrast violations
in all ten dark-theme states. After the dark palette change, Chromium
156.0.8078.79 and axe-core 4.11.0 reported 27–30 passing rules per scan,
zero violations and zero incomplete rules across all twenty scans. A later run with
the installed staging check enabled passed all twenty-four scans, including
the verified and unavailable staging states. Adding the operations overview
brought the count to 28 scans, all with zero violations and incomplete rules.
The install, audit and restore
screens use the local comparison projections.
The configuration and backup screens read real disposable files, first
valid and then removed. The human guided-workflow gate and authenticated
management integration remain open. [Installed scan results](INSTALLED-AXE-4.11.0.json)

The installed hybrid package includes a private offline restore staging
command. Supply the archive and independently retained backup binding,
a private operator-owned staging directory, and the intended destination.

```sh
python3 -B stage_restore.py backup.zip backup-binding.json private/staged.sqlite \
  --tenant tenant --project project --target recovery --schema-epoch 1
```

The command verifies the bounded archive, binds the destination, and
publishes the three verified backup members to a new staging database.
A repeated command reads back the exact stage. The redacted report leaves
store consistency and audit continuity pending for the restore review.
The command has no management listener or activation operation.

The December 7 staging package reproduced byte-for-byte with 13 files,
76,310 uncompressed bytes and a 25,378-byte archive for the same release
label. On Chromium 156.0.8078.79, a single sandbox sample measured
780.17 ms browser startup and initial render and 24.02 ms audit navigation.
The sampled server and browser-tree RSS peaks were 28,762,112 and 949,776,384
bytes. These shared-sandbox measurements cover the installed hybrid fixture.

The installed `stage_restore.py --verify-only` command reopens an existing
destination-bound stage against the fixed backup archive and its independent
binding. It emits the same redacted status as the installed hybrid shell's
`/api/staging` and native HTML `/staging` pages. Configure that shell with
`--backup ARCHIVE BINDING --staging FILE TENANT PROJECT TARGET`. Missing or
conflicting evidence returns an unavailable status. Checking never creates
a missing stage. A staged result leaves store consistency and audit continuity
pending for independent review.

The hybrid shell opens the operations overview at `/` when the operator
has bound local checks. Each read checks the configured inputs afresh and
reports which checks passed or became unavailable. The same redacted report
is available at `/api/overview` and from the installed hybrid command with
`--json --page overview` plus the same fixed input arguments. CLI exit code
1 indicates an unavailable configured check. The readback is scoped to the
configured offline files. Authenticated live service health, ledger audit
continuity and protected restore activation retain their own requirements.

Use `stage_restore.py --verify-stores` with the same archive, binding and
destination arguments for a read-only database check. The installed hybrid
server accepts the same flag alongside its fixed staging configuration.
After confirming the destination and exact staged member bytes, it runs
SQLite integrity and foreign-key checks on both database images. CLI, API
and native HTML report the result. A failed database check makes the
operations overview unavailable. Cross-store consistency, audit continuity
and restore activation retain their separate review requirements.


### Export offline diagnostics

With fixed configuration, backup or staging checks enabled, the installed
hybrid Operations overview offers **Download redacted diagnostics**. The
loopback API endpoint `GET /api/diagnostics` downloads the same canonical
JSON that the installed command emits. For example:

```sh
python3 -B ui_comparison.py hybrid --config local-config.json --backup backup.zip backup-binding.json \
  --page diagnostics --json > writ-diagnostics.json
```

The bundle reports only the configured offline checks, their fixed status
and diagnostic codes, and available restore verification results. An
unavailable check remains visible in a successfully exported bundle.
Input paths, key material, database rows, logs and environment values are
excluded. This supplies the offline support-bundle operation under CC-AD10,
CC-SEC-05 and CC-UX-08; service and enterprise diagnostics still require
their authenticated management boundaries.

For the staged local ledger and snapshot pair, supply
`stage_restore.py --verify-snapshot-links LEDGER_ID` with the archive, binding
and destination arguments above. Obtain the ledger identity independently.
The command checks both images' physical integrity and foreign keys, their
recorded ledger identities and schema families (ledger v6/v7 and snapshot
v1), and both the current and last protected promotion's snapshot references
in the bound project. Each reference must resolve to the same tenant, project,
snapshot ID and manifest digest. Other stores, snapshot content verification,
independent audit continuity and service activation retain their own checks.

A December 8 disposable recovery exercise used a stopped broker-created v6
ledger and its actual bound snapshot store from the local provisioning
rehearsal. The source contained one scoped workflow, one snapshot and one
workflow event. The exercise held both owner locks when copying the
originals, captured the private copies under both locks, and saved the scoped
workflow event with the images. It retained the manifest binding separately.
OpenSSL 3.5.9 CMS encrypted the ZIP with AES-256-GCM and a disposable RSA-3072
OAEP-SHA256 recipient. Only the disposable copy of the clear archive and
source images was then removed. The exercise decrypted the 435,870-byte
envelope, reverified the manifest, staged the bytes, checked the workflow
snapshot links and recovered the exact workflow event. A modification to
the authentication tag failed decryption.

In this single offline run, the interval from the capture boundary to
simulated loss was 16.44 ms with zero intervening writes. Simulated loss
to the cross-checked stage took 287.87 ms. Live service RPO, RTO and SLO
require the deployment objectives and an accountable operator's activation
exercise. The protected backup profile still needs the scope-bound
recipient admission and revocation policy, separately held recovery keys,
a common recovery point for the effect, graph and other supported stores,
and an independently anchored audit head. The broker's ingress, permit,
acceptance-record and runner keys have other assigned purposes.

The native operator archive also ships
`m12/migration-fixtures/recover_local_stores.py` for a stopped local
installation using the controlled SQLite effect adapter. Its independently
pinned JSON profile has the fields `contract` (`writ-controlled-local-recovery/1`),
`ledger_id`, positive integer `generation`, positive integer `max_bytes`
and `recipient_sha256` (SHA-256 of the exact PEM recipient certificate).
This profile covers the whole installation. The owner controls its ledger,
effect and snapshot databases and their existing `.owner` locks. Use
private encrypted scratch and a separate private destination directory.

    python3 -E -B recover_local_stores.py capture --profile PROFILE --profile-sha256 PIN \
      --recipient CERT --scratch PRIVATE --ledger LEDGER --effects EFFECTS --snapshots SNAPSHOTS \
      --destination GENERATION.cms

Retain the returned SHA-256 separately. The program takes the three real
owner locks together, snapshots committed SQLite state including WAL, and
checks exact schema, ledger identities, scoped workflow snapshot references,
and the two-way mapping between controlled outcomes and terminal receipts.
It preserves uncertain dispatches and consumes no permits. Only CMS
ciphertext is published. Capture refuses to overwrite a generation.
Rotate the recovery recipient using a new pinned profile and generation
and retain the previous generation's opening credential with the
independent recovery owner for its authorized lifetime.

    python3 -E -B recover_local_stores.py restore --profile PROFILE --profile-sha256 PIN \
      --recipient CERT --scratch PRIVATE --archive GENERATION.cms --archive-sha256 CAPTURE_PIN \
      --key RECOVERY_KEY --destination PRIVATE_STAGE

The restore checks ciphertext and profile commitments, authenticates CMS,
rechecks each recovered database and publishes three private SQLite files
atomically. An exact repeated restore verifies the prior publication.
The default OpenSSL CMS backend uses the explicit default provider,
AES-256-GCM and RSA-OAEP-SHA256. The recovery-key file belongs to the
separately authorized offline recovery operator. Scrub disposable scratch
after process interruption. Destination activation, external KMS admission,
other adapter cohorts and cross-server recovery use the deployment owners.

The full native Linux installation also supports
`writ-controlled-local-recovery/2` for a broker using the same controlled
effect and snapshot owners and a separate SQLite Recall authority. Include
a `recall` object with the independently retained `tenant`, `project`,
`store_id`, `revision`, `state_sha256` and `operations_sha256` from the
Recall owner's restore checkpoint. Supply its database with `--recall DB`
at capture. The operator holds the Recall writer reservation alongside the
three stopped-owner locks, captures the four stores, and verifies the
decoded Recall state and complete mutation journal against that checkpoint.
Restore revalidates all four members before publishing the stage. A busy
Recall owner, changed receipt journal or missing owner prevents completion.
The conventional source-loss exercise recovered a consented memory and its
exact operation receipt from the encrypted four-store generation.

For an installation with the local M6/M7 Control Center and SQLite Recall,
use `writ-controlled-local-recovery/3`. Supply the same four owners and
add the following arguments to capture:

    --management MANAGEMENT_DB --identity IDENTITY_DB --knowledge-policy POLICY_DB \
      --publication-registry REGISTRY_DB --catalog CATALOG_DIRECTORY

The independently retained profile adds a `control` object. Its `stores`
map contains complete SQLite schema, row and allocation-sequence commitments
under `management`, `identity`, `knowledge_policy` and `publication_registry`.
For each database run the installed
`python3 -E -s -S -B m12/migration-fixtures/management_recovery.py DATABASE`
against the independently retained checkpoint. Record `policy_digest`,
`checkpoint_revision`, `checkpoint_digest` and `generation` from the
scope's selected knowledge publication. Set `verifier_sha256` to the
reviewed installation's `bin/writ-manage-local` executable digest. The
capture and restore commands use that installed verifier by default.
`--control-verifier PATH` selects an explicit executable with the same pin.

Only the installation's recovery owner should acquire this whole-installation
image. The encrypted cohort includes the identity catalog and management
history. Capture holds writer reservations on all four additional SQLite
stores, the publication owner lock and the M7 catalog lock with the previous
four owners. The staged verifier reads the M7 checkpoint and selected
generation, reconstructs publication and audit history, and checks stored
management intent contexts. All nine members must verify together before
the stage becomes visible. Activate recovered identity, publication, keys,
browser sessions and effects only through their current authorities.

A disposable capture of the nine members measured 241.70 ms and produced
649,931 encrypted bytes. Restoring and verifying an inert stage measured
244.74 ms. The source remained available for comparison. An active policy
writer, a repinned malformed publication, and a repinned policy selecting
the wrong M7 generation each prevented capture. The service recovery
objectives and the accountable outage drill remain open.

A subsequent loss rehearsal used the shipped controlled-cohort CLI on
disposable copies of the actual provisioned v6 ledger, scoped immutable
snapshot and bound controlled-effect database. With no intervening writes,
capture start to loss of those copies was 172.59 ms. Loss to the verified
three-file stage and exact workflow history readback was 171.60 ms. The
CMS envelope was 468,019 bytes. Service activation and a measured live
deployment SLO remain outstanding.

### Separately owned recovery catalogs

The full Linux operator `m12/migration-fixtures/owner_recovery.py` can
add custodian, disposition, installer-integration and custom-contract
catalogs to the same capture interval. The main operator receives
commitments and encrypted image references. Each source owner retains
its own database, private scratch and recipient. First-management-admin
and project/account history stored directly in the identity database is
already part of the nine-member local image.

For each owner pin a private `writ-owned-catalog-recovery/1` profile with
`name`, `kind` (`key-custody`, `project-disposition`,
`installer-integration` or `contract-registry`), the hexadecimal 64-character
common `cut` identifier, `logical_sha256` from the independent
`management_recovery.py DATABASE` commitment, `recipient_sha256` and
`max_bytes`. Each authority captures its complete dedicated catalog.
Use separate participants for separately owned disposition and retention
rosters. Input verification checks the installed schema, SQLite integrity,
foreign keys, allocation state and every committed row before sealing.
The original key files, KMS credentials, graph credentials, step-up
issuers and any configured host executables remain with their owners.

Under each source owner's identity, start the one-shot capture:

    python3 -E -s -S -B owner_recovery.py capture --database OWNER_DB \
      --profile OWNER_PROFILE --profile-sha256 PIN --recipient CERT \
      --scratch PRIVATE --destination NEW_OWNER_CMS --timeout SECONDS \
      --socket OWNER_SOCKET --coordinator-uid COORDINATOR_UID

When the coordinator has a different UID, use an owner-controlled,
traversable socket directory and `--socket-group COORDINATOR_GROUP`.
Pin the separate coordinator profile `writ-separated-owner-cut/1` with
`primary_kind` (`local` or `enterprise`), `primary_profile_sha256`,
the same `cut` and an `owners` array. Each entry binds its `name`,
numeric OS `uid`, absolute `socket` and `profile_sha256`. The
coordinator runs the installed primary capture using its normal arguments:

    python3 -E -s -S -B owner_recovery.py coordinate --profile CUT_PROFILE \
      --profile-sha256 PIN --scratch PRIVATE --destination CUT_RECEIPT \
      --timeout SECONDS -- PRIMARY_CAPTURE_ARGUMENTS

The owner holds a SQLite writer reservation until the primary capture
finishes. The coordinator and each owner check live OS peer identity and
the specific capture challenge. Persist the returned cut receipt SHA-256
independently. If a source disconnects, independently produced images
can remain on disk; a missing cut receipt requires a new common generation.

For restore, each owner runs `stage` with its `--profile`, `--profile-sha256`,
`--scratch`, `--recipient`, independent `--key`, `--archive` and
`--archive-sha256`, plus `--cut-receipt`, `--cut-sha256` and a private
`--destination`. The operator decrypts and verifies the actual SQLite data.
It publishes an inert ZIP containing the profile commitment and `owner.sqlite`.
Deployment owners must independently revalidate current roles, grants,
holds, releases, installer inputs and contract selection before deciding
whether any recovered data may become active. Capturing the private
metadata catalog confers no right to operate other stores referenced by it.

The conventional common-cut drill exercised four independently pinned
recipient keys and catalogs with a local broker, effect and snapshot
capture. With zero intervening writes, capture start to loss of all
seven original databases measured 544.77 ms. Loss to verified staging
of all seven measured 885.64 ms. The exercise recovered the original
logical commitments, rejected another owner's key and confirmed repeat
staging. The separate PostgreSQL/Neo4j native drill and the nine-member
local management/Recall drill retain their own measured scope.
