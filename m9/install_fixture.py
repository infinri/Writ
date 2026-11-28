"""Offline local installation, update and interruption planning for synthetic releases."""

from dataclasses import asdict, dataclass
from enum import Enum
import json
import re

from backup_fixture import BackupIdentity, plan_restore, sha256


RELEASE_CONTRACT = "writ-m9-release-fixture/1"
PLAN_CONTRACT = "writ-m9-install-plan-fixture/1"


def canonical(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


@dataclass(frozen=True)
class Release:
    source_revision: str
    generation: int
    package_sha256: str
    schema_epochs: tuple[int, ...]

    def __post_init__(self):
        if type(self.source_revision) is not str or not re.fullmatch(r"[a-f0-9]{40}", self.source_revision):
            raise ValueError("expected exact release source revision")
        if type(self.generation) is not int or self.generation < 1:
            raise ValueError("expected positive release generation")
        if type(self.package_sha256) is not str or not re.fullmatch(r"[a-f0-9]{64}", self.package_sha256):
            raise ValueError("expected pinned package bytes")
        if (type(self.schema_epochs) is not tuple or not self.schema_epochs
                or any(type(epoch) is not int or epoch < 1 for epoch in self.schema_epochs)
                or self.schema_epochs != tuple(sorted(set(self.schema_epochs)))):
            raise ValueError("expected sorted distinct compatible schema epochs")

    def manifest(self):
        return canonical({"contract": RELEASE_CONTRACT, **asdict(self)})

    @property
    def manifest_sha256(self):
        return sha256(self.manifest())


@dataclass(frozen=True)
class Installation:
    identity: BackupIdentity
    release: Release

    def __post_init__(self):
        if (type(self.identity) is not BackupIdentity or type(self.release) is not Release
                or self.identity.source_revision != self.release.source_revision
                or self.identity.generation != self.release.generation
                or self.identity.schema_epoch not in self.release.schema_epochs):
            raise ValueError("installation identity differs from its release")

    @property
    def scope(self):
        return self.identity.tenant, self.identity.project


@dataclass(frozen=True)
class InstallPlan:
    current: Installation | None
    target: Installation
    backup_manifest_sha256: str | None
    steps: tuple[str, ...]

    @property
    def plan_sha256(self):
        return sha256(canonical({"contract": PLAN_CONTRACT, **asdict(self)}))


def plan_install(target, package, *, expected_release_manifest_sha256, current=None,
                 backup_raw=None, backup_files=None, expected_backup_manifest_sha256=None):
    """Plan a fresh installation or a dual-compatible update over verified fixture inputs."""
    if (type(target) is not Installation or type(package) is not bytes
            or type(expected_release_manifest_sha256) is not str
            or target.release.manifest_sha256 != expected_release_manifest_sha256
            or target.release.package_sha256 != sha256(package)):
        raise ValueError("target release manifest or package differs from expected bytes")
    if current is not None and (type(current) is not Installation or current.scope != target.scope):
        raise ValueError("update scope differs from the exact installed scope")

    backup_inputs = backup_raw, backup_files, expected_backup_manifest_sha256
    if current is None or current == target:
        if any(value is not None for value in backup_inputs):
            raise ValueError("backup inputs require an installed release to update")
        if current is not None:
            return InstallPlan(current, target, None, ())
        return InstallPlan(None, target, None, (
            "stage-release", "initialize-empty-store", "verify-initialized-store",
            "activate-release", "verify-active-release", "record-completion",
        ))

    if target.identity.generation <= current.identity.generation:
        raise ValueError("update generation must advance")
    old_epoch = current.identity.schema_epoch
    new_epoch = target.identity.schema_epoch
    if (new_epoch < old_epoch or new_epoch not in current.release.schema_epochs
            or old_epoch not in target.release.schema_epochs):
        raise ValueError("update must preserve dual release and schema compatibility")
    if any(value is None for value in backup_inputs):
        raise ValueError("update requires the exact pre-update backup")
    restore = plan_restore(
        backup_raw, backup_files, expected_identity=current.identity,
        expected_manifest_sha256=expected_backup_manifest_sha256,
        target_schema_epoch=old_epoch,
    )
    migration = ("prepare-compatible-schema", "verify-compatible-schema") if new_epoch != old_epoch else ()
    return InstallPlan(current, target, restore.manifest_sha256, (
        "verify-pre-update-backup", "stage-release", *migration,
        "activate-release", "verify-active-release", "record-completion",
    ))


class Phase(Enum):
    STAGED = "staged"
    STORE_READY = "store-ready"
    ACTIVATED = "activated"
    COMPLETED = "completed"


@dataclass(frozen=True)
class Checkpoint:
    plan_sha256: str
    phase: Phase


@dataclass(frozen=True)
class Observation:
    """Observed synthetic state outside the progress record."""

    scope: tuple[str, str]
    active_manifest_sha256: str | None
    staged_manifest_sha256: str | None
    schema_epoch: int | None


def plan_recovery(plan, checkpoint, observed):
    """Require checkpoint and inventory agreement before planning a reversal."""
    if type(plan) is not InstallPlan or type(checkpoint) is not Checkpoint or type(observed) is not Observation:
        raise ValueError("expected exact plan, checkpoint and inventory")
    if (type(checkpoint.phase) is not Phase or type(checkpoint.plan_sha256) is not str
            or checkpoint.plan_sha256 != plan.plan_sha256):
        raise ValueError("checkpoint differs from the exact install plan")
    phase = checkpoint.phase
    already_installed = not plan.steps
    if already_installed and phase is not Phase.COMPLETED:
        raise ValueError("an already-installed release has no pending stages")

    before, target = plan.current, plan.target
    if phase is Phase.STORE_READY and before is not None and before.identity.schema_epoch == target.identity.schema_epoch:
        raise ValueError("a code-only update has no store-ready checkpoint")
    active = before.release.manifest_sha256 if before is not None else None
    candidate = target.release.manifest_sha256
    schema = before.identity.schema_epoch if before is not None else None
    if phase is not Phase.STAGED:
        schema = target.identity.schema_epoch
    if phase in (Phase.ACTIVATED, Phase.COMPLETED):
        active = candidate
    staged = None if phase is Phase.COMPLETED else candidate
    expected = Observation(target.scope, active, staged, schema)
    if observed != expected or type(observed.schema_epoch) is not type(schema):
        raise ValueError("checkpoint and observed inventory disagree")

    if phase is Phase.COMPLETED:
        return ()
    if phase is Phase.STAGED:
        return ("discard-staged-release",)
    if phase is Phase.STORE_READY:
        return ("preserve-store", "discard-staged-release")
    if before is None:
        return ("quiesce-release", "deactivate-release", "preserve-store", "discard-staged-release")
    return (
        "quiesce-release", "verify-previous-runtime-compatibility",
        "reactivate-previous-release", "preserve-store", "discard-staged-release",
    )
