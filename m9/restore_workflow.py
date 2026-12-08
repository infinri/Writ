"""Offline restore staging and recovery over verified backup fixture inputs."""

from collections.abc import Mapping
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from enum import Enum
import re
import sqlite3

from backup_fixture import BackupIdentity, RestorePlan, plan_restore, sha256
from install_fixture import canonical

CONTRACT = "writ-m9-restore-workflow-fixture/1"


class RestorePhase(Enum):
    PREVIEW = "preview"
    STAGED = "staged"
    REVIEW_READY = "review-ready"


@dataclass(frozen=True)
class Destination:
    scope: tuple[str, str]
    restore_target: str
    schema_epoch: int


@dataclass(frozen=True)
class RestoreProgress:
    backup: RestorePlan
    destination: Destination
    phase: RestorePhase = RestorePhase.PREVIEW

    @property
    def binding(self):
        return sha256(canonical({
            "contract": CONTRACT,
            "backup": asdict(self.backup),
            "destination": asdict(self.destination),
        }))


@dataclass(frozen=True)
class VerificationReport:
    binding: str
    store_consistent: bool
    audit_continuous: bool


def preview_restore(raw, files, *, expected_identity, expected_manifest_sha256, destination):
    """Verify backup bytes and exact destination compatibility before preview."""
    if (type(destination) is not Destination or type(expected_identity) is not BackupIdentity
            or destination.scope != (expected_identity.tenant, expected_identity.project)
            or type(destination.restore_target) is not str
            or not 1 <= len(destination.restore_target) <= 96):
        raise ValueError("restore destination differs from expected scope or identity")
    backup = plan_restore(
        raw, files, expected_identity=expected_identity,
        expected_manifest_sha256=expected_manifest_sha256,
        target_schema_epoch=destination.schema_epoch,
    )
    return RestoreProgress(backup, destination)


def stage_restore(progress, binding, raw, staged_files):
    """Verify read-back staging bytes before moving to consistency checks."""
    if binding != progress.binding or progress.phase is not RestorePhase.PREVIEW:
        raise ValueError("restore staging differs from active preview")
    verify_staged_backup(progress, raw, staged_files)
    return replace(progress, phase=RestorePhase.STAGED)


def verify_staged_backup(progress, raw, files):
    plan_restore(
        raw, files, expected_identity=progress.backup.identity,
        expected_manifest_sha256=progress.backup.manifest_sha256,
        target_schema_epoch=progress.destination.schema_epoch,
    )


def _load_staged_image(db, name, image):
    if not image.startswith(b"SQLite format 3\x00"):
        return False
    # Deserialization cannot read WAL-mode headers. Use a private validation
    # copy of the self-contained backup, retaining the independently pinned bytes.
    if image[18:20] == b"\x02\x02":
        image = image[:18] + b"\x01\x01" + image[20:]
    elif image[18:20] != b"\x01\x01":
        return False
    db.deserialize(image, name=name)
    return (db.execute(f"PRAGMA {name}.integrity_check").fetchall() == [("ok",)]
            and db.execute(f"PRAGMA {name}.foreign_key_check").fetchone() is None)


def _snapshot_links_match(db, scope, ledger_id):
    if not re.fullmatch("[0-9a-f]{32}", ledger_id):
        return False
    for name, versions, table in (("main", ("writ-ledger-6", "writ-ledger-7"), "workflows"),
                                  ("artifacts", ("writ-snapshots-1",), "snapshots")):
        if db.execute(f"""SELECT count(*) FROM {name}.sqlite_schema
                WHERE type='table' AND name IN ('meta', ?)""", (table,)).fetchone() != (2,):
            return False
        metadata = dict(db.execute(f"""SELECT key,value FROM {name}.meta
                        WHERE key IN ('ledger_id','schema_version')"""))
        if metadata.get("ledger_id") != ledger_id or metadata.get("schema_version") not in versions:
            return False
    # A current reference can differ from the last protected promotion.
    # Both pairs must identify snapshots in the workflow's own project.
    missing = db.execute("""
        WITH refs AS (
            SELECT tenant_id,project_id,artifact_snapshot_id AS id,artifact_digest AS digest
            FROM main.workflows WHERE tenant_id=?1 AND project_id=?2
            UNION ALL
            SELECT tenant_id,project_id,last_snapshot_id,last_artifact_digest
            FROM main.workflows WHERE tenant_id=?1 AND project_id=?2
            AND (last_receipt_id IS NOT NULL OR last_snapshot_id IS NOT NULL OR last_artifact_digest IS NOT NULL)
        )
        SELECT 1 FROM refs WHERE NOT EXISTS (
            SELECT 1 FROM artifacts.snapshots s WHERE s.tenant_id=refs.tenant_id
              AND s.project_id=refs.project_id AND s.snapshot_id=refs.id AND s.manifest_digest=refs.digest
        ) LIMIT 1
    """, scope).fetchone()
    return missing is None


def verify_staged_sqlite(progress, *, observed_destination, raw, files, ledger_id=None):
    """Verify both pinned images and optionally the scoped workflow-to-snapshot references."""
    if progress.phase is not RestorePhase.STAGED or observed_destination != progress.destination:
        raise ValueError("SQLite check differs from the staged restore destination")
    verify_staged_backup(progress, raw, files)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("ATTACH DATABASE ':memory:' AS artifacts")
        db.execute("PRAGMA query_only = ON")
        try:
            if not _load_staged_image(db, "main", files["ledger.sqlite"]):
                return False
            if not _load_staged_image(db, "artifacts", files["snapshots.sqlite"]):
                return False
            return ledger_id is None or _snapshot_links_match(db, observed_destination.scope, ledger_id)
        except sqlite3.DatabaseError:
            return False


def review_restore(progress, report):
    """Require exact-bound synthetic verification before operator review."""
    if (progress.phase is not RestorePhase.STAGED or type(report) is not VerificationReport
            or progress.binding != report.binding):
        raise ValueError("restore verification differs from staged plan")
    if report.store_consistent is not True or report.audit_continuous is not True:
        raise ValueError("restore requires store consistency and audit continuity")
    return replace(progress, phase=RestorePhase.REVIEW_READY)


def restore_recovery(progress, *, observed_binding, staged_present):
    """Describe recovery actions for independently observed synthetic inventory."""
    if type(staged_present) is not bool:
        raise ValueError("expected observed staging presence")
    expected_binding = progress.binding if staged_present else None
    if (observed_binding != expected_binding
            or staged_present != (progress.phase is not RestorePhase.PREVIEW)):
        return ("reconcile-staging-inventory",)
    if not staged_present:
        return ("restart-preview",)
    if progress.phase is RestorePhase.REVIEW_READY:
        return ("preserve-staged-backup", "request-operator-review")
    return ("preserve-staged-backup", "verify-store-consistency", "verify-audit-continuity")


def restore_recovery_from_readback(progress, *, observed_destination, staged_backup):
    """Derive recovery from newly read manifest and file bytes at the expected destination."""
    if observed_destination != progress.destination:
        return ("reconcile-staging-inventory",)
    if staged_backup is None:
        return restore_recovery(progress, observed_binding=None, staged_present=False)
    if not isinstance(staged_backup, (tuple, list)) or len(staged_backup) != 2:
        return ("reconcile-staging-inventory",)
    raw, files = staged_backup
    if not isinstance(files, Mapping):
        return ("reconcile-staging-inventory",)
    try:
        verify_staged_backup(progress, raw, files)
    except ValueError:
        return ("reconcile-staging-inventory",)
    return restore_recovery(progress, observed_binding=progress.binding, staged_present=True)
