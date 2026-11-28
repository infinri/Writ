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
