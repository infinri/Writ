"""Offline manifest and restore planning over synthetic managed backup bytes."""

from dataclasses import asdict, dataclass
import hashlib
import json
import re


CONTRACT = "writ-m9-backup-fixture/1"
MEMBERS = ("audit.jsonl", "ledger.sqlite", "snapshots.sqlite")


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class BackupIdentity:
    tenant: str
    project: str
    source_revision: str
    generation: int
    schema_epoch: int

    def __post_init__(self):
        for value in (self.tenant, self.project):
            if type(value) is not str or not re.fullmatch(r"[a-z][a-z0-9._-]{0,95}", value):
                raise ValueError("invalid backup scope")
        if type(self.source_revision) is not str or not re.fullmatch(r"[a-f0-9]{40}", self.source_revision):
            raise ValueError("expected exact source revision")
        if any(type(value) is not int or value < 1 for value in (self.generation, self.schema_epoch)):
            raise ValueError("expected positive generation and schema epoch")


@dataclass(frozen=True)
class RestorePlan:
    identity: BackupIdentity
    manifest_sha256: str
    verify_and_restore: tuple[str, ...]
    rebuild: tuple[str, ...]

    def summary(self):
        """Project the verified fixture into a shared CLI and Control Center view."""
        return {
            "identity": asdict(self.identity),
            "manifest_sha256": self.manifest_sha256,
            "manifest_integrity": "verified",
            "store_consistency": "requires-restore-drill",
            "audit_continuity": "requires-restore-drill",
            "rebuild": list(self.rebuild),
        }


def inventory(identity, files):
    """Describe the complete authoritative fixture set in canonical order."""
    if type(identity) is not BackupIdentity:
        raise ValueError("expected exact backup identity")
    if set(files) != set(MEMBERS) or any(type(value) is not bytes for value in files.values()):
        raise ValueError("expected exactly the authoritative backup byte streams")
    manifest = {
        "contract": CONTRACT,
        "identity": asdict(identity),
        "members": [
            {"name": name, "size": len(files[name]), "sha256": sha256(files[name])}
            for name in MEMBERS
        ],
    }
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def plan_restore(raw, files, *, expected_identity, expected_manifest_sha256, target_schema_epoch):
    """Bind expected inventory, bytes and target compatibility before producing a plan."""
    if (type(raw) is not bytes or type(expected_manifest_sha256) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", expected_manifest_sha256)
            or sha256(raw) != expected_manifest_sha256):
        raise ValueError("backup manifest differs from the expected digest")
    if raw != inventory(expected_identity, files):
        raise ValueError("backup manifest differs from the expected identity or stored bytes")
    if type(target_schema_epoch) is not int or target_schema_epoch != expected_identity.schema_epoch:
        raise ValueError("backup schema is incompatible with the restore target")
    return RestorePlan(expected_identity, expected_manifest_sha256,
                       ("ledger.sqlite", "snapshots.sqlite", "audit.jsonl"), ("catalog-index",))
