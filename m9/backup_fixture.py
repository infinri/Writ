"""Offline manifest and restore planning over synthetic managed backup bytes."""

from contextlib import closing
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3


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
    return _inventory(identity, {name: (len(data), sha256(data)) for name, data in files.items()})


def _inventory(identity, members):
    manifest = {
        "contract": CONTRACT,
        "identity": asdict(identity),
        "members": [
            {"name": name, "size": members[name][0], "sha256": members[name][1]}
            for name in MEMBERS
        ],
    }
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


@dataclass(frozen=True)
class SnapshotSources:
    """Store paths and audit bytes supplied under one coordinator lease."""

    identity: BackupIdentity
    ledger: Path
    snapshots: Path
    audit: bytes


def _capture_sqlite(path, max_bytes=None):
    source_uri = Path(path).absolute().as_uri() + "?mode=ro"

    with closing(sqlite3.connect(source_uri, uri=True, timeout=0)) as source:
        page_size = 0
        if max_bytes is not None:
            source.execute("BEGIN")
            # Keep the image pinned while checking logical pages, including WAL.
            pages = source.execute("PRAGMA page_count").fetchone()[0]
            page_size = source.execute("PRAGMA page_size").fetchone()[0]
            if pages * page_size > max_bytes:
                raise ValueError("coordinated SQLite snapshot exceeds the backup payload limit")

        def check_progress(status, _remaining, total):
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ValueError("coordinated SQLite snapshot is busy")
            if max_bytes is not None and total * page_size > max_bytes:
                raise ValueError("coordinated SQLite snapshot exceeds the backup payload limit")

        with closing(sqlite3.connect(":memory:")) as copy:
            source.backup(copy, pages=256, progress=check_progress)
            data = copy.serialize()
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("coordinated SQLite snapshot exceeds the backup payload limit")
        return data


def capture_backup(identity, coordinated_sources, *, max_payload_bytes=None):
    """Capture complete images while the caller holds a shared consistency boundary.

    The coordinator must keep both stores and the audit cut at the supplied
    identity until its context exits, or raise if that guarantee was lost.
    """
    if type(identity) is not BackupIdentity:
        raise ValueError("expected exact backup identity")
    if max_payload_bytes is not None and (type(max_payload_bytes) is not int or max_payload_bytes <= 0):
        raise ValueError("expected a positive backup payload limit")
    with coordinated_sources as sources:
        if (type(sources) is not SnapshotSources or sources.identity != identity
                or type(sources.audit) is not bytes):
            raise ValueError("snapshot sources differ from the requested backup")
        remaining = max_payload_bytes
        if remaining is not None:
            remaining -= len(sources.audit)
            if remaining < 0:
                raise ValueError("coordinated audit exceeds the backup payload limit")
        files = {"audit.jsonl": sources.audit}
        for name, path in (("ledger.sqlite", sources.ledger), ("snapshots.sqlite", sources.snapshots)):
            files[name] = _capture_sqlite(path, remaining)
            if remaining is not None:
                remaining -= len(files[name])
    return inventory(identity, files), files


def plan_restore(raw, files, *, expected_identity, expected_manifest_sha256, target_schema_epoch):
    """Bind expected inventory, bytes and target compatibility before producing a plan."""
    return _verified_plan(raw, inventory(expected_identity, files), expected_identity,
                          expected_manifest_sha256, target_schema_epoch)


def _verified_plan(raw, rebuilt, expected_identity, expected_manifest_sha256, target_schema_epoch):
    if (type(raw) is not bytes or type(expected_manifest_sha256) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", expected_manifest_sha256)
            or sha256(raw) != expected_manifest_sha256):
        raise ValueError("backup manifest differs from the expected digest")
    if raw != rebuilt:
        raise ValueError("backup manifest differs from the expected identity or stored bytes")
    if type(target_schema_epoch) is not int or target_schema_epoch != expected_identity.schema_epoch:
        raise ValueError("backup schema is incompatible with the restore target")
    return RestorePlan(expected_identity, expected_manifest_sha256,
                       ("ledger.sqlite", "snapshots.sqlite", "audit.jsonl"), ("catalog-index",))
