# Incident response and recovery

<a id="primary-goal"></a>
<a id="ambiguous-effects"></a>

## Priority triage

| Observation | Operator action |
| --- | --- |
| Policy, credential or approval state cannot be verified | Pause affected privileged operations. Retain the last verified policy version and approval history for investigation. Resume only after the authority can validate current state. |
| An effect was dispatched but the outcome is unknown | Preserve the broker attempt, receipt and scoped idempotency key. Reconcile with the effect owner before considering another dispatch. |
| Ledger damage or a gap in audit history | Isolate affected writers, preserve the source and verify a recovery point in a separate destination. |
| Retrieval or graph service outage | Record degraded evidence availability. Keep authorization with the policy and broker owners. |

<a id="forensics"></a>

Record the component and revision, tenant and project, request and attempt identifiers, policy version, affected grants, and the last independently verified audit position. Keep credentials and private data with their designated owners. [Security reporting](../../SECURITY.md)

## Restore a stopped local profile

Use the local recovery operator for an encrypted archive produced by `recover_local_stores.py capture` or its scheduled wrapper. The capture profile binds the participating stores and expected commitments. The base set comprises ledger, effects and snapshots. Broader profiles include Recall and management stores. The installation's backup owner supplies the capture window, recipient and retention policy. [Scheduled capture and drill readback](../../m9/management/README.md#scheduled-local-capture-and-restore-drill-readback)

Run the following from the root of the verified native distribution. Supply the pinned capture profile and ciphertext digest from an independent record, the recipient certificate and its private key, a private scratch directory and a new stage path under a private operator-owned directory.

```sh
/usr/bin/python3 -E -s -S -B m12/migration-fixtures/recover_local_stores.py restore \
  --profile "$CAPTURE_PROFILE" --profile-sha256 "$PROFILE_SHA256" \
  --recipient "$RECIPIENT_CERT" --archive "$ARCHIVE" --archive-sha256 "$ARCHIVE_SHA256" \
  --key "$RECIPIENT_KEY" --scratch "$PRIVATE_SCRATCH" --destination "$RESTORE_STAGE"
```

On success the command prints a JSON receipt binding the profile and archive. It stages and verifies the captured stores against that profile. Save the receipt for the recovery review. An existing stage must agree with the recovered files. The separate `m9/check_backup.py` and `m9/stage_restore.py` tools accept an offline Control Center backup with its own binding and archive format.

## Enterprise recovery

Enterprise operators can open the shipped `m10/postgres/README.md` for the profile and restore procedure. The delivery includes `m10/postgres/native_recovery.py` for a dedicated PostgreSQL ledger, audit sink and offline Neo4j cohort. Its `capture`, `stage` and `verify-restored` operations have separate inputs. The operator restores staged dumps into an isolated target and runs the verifier against the restored stores. A successful drill applies to that profile and recovery point. Production failover and recovery-time objectives still require qualification.

## Recovery acceptance

Before reopening writers, verify the installation scope and schema, active policy, approval consumption, audit continuity and any unresolved effects against the independent records. Record the owners' results and authorization to cut over. Software image rollback and restoration of operational data have distinct owners and evidence. [Image rollback](deployment.md#upgrade-and-rollback) · [Legacy approval collision procedure](../../m12/migration-fixtures/LEGACY-APPROVAL-RECOVERY.md)
