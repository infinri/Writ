"""Offline restore staging and recovery over verified backup fixture inputs."""

from collections.abc import Mapping
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from enum import Enum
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


def verify_staged_sqlite(progress, *, observed_destination, raw, files):
    """Check physical consistency and foreign keys in both exact staged SQLite streams."""
    if progress.phase is not RestorePhase.STAGED or observed_destination != progress.destination:
        raise ValueError("SQLite check differs from the staged restore destination")
    verify_staged_backup(progress, raw, files)
    for name in ("ledger.sqlite", "snapshots.sqlite"):
        image = files[name]
        if not image.startswith(b"SQLite format 3\x00"):
            return False
        # A self-contained WAL-mode image stores format version 2 in bytes 18 and 19.
        # SQLite deserialization cannot open a WAL file, so switch only the private
        # validation copy to rollback mode. The stored and verified bytes stay exact.
        versions = image[18:20]
        if versions == b"\x02\x02":
            image = image[:18] + b"\x01\x01" + image[20:]
        elif versions != b"\x01\x01":
            return False
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA query_only = ON")
            try:
                db.deserialize(image)
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    return False
                if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    return False
            except sqlite3.DatabaseError:
                return False
    return True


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
