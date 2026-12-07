"""Durable publication and exact readback for a coordinated Writ backup."""

from dataclasses import dataclass
from hashlib import sha256 as new_sha256
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from backup_fixture import (
    MEMBERS, BackupIdentity, RestorePlan, _inventory, _verified_plan, capture_backup, plan_restore, sha256,
)


MANIFEST = "manifest.json"
ARCHIVE_MEMBERS = (MANIFEST, *MEMBERS)
MAX_METADATA_BYTES = 64 * 1024


class BackupConflict(ValueError):
    """The observed backup does not confirm the requested manifest and identity."""


class BackupPublicationUncertain(OSError):
    """Exact visible state was found, but its durability could not be confirmed."""

    def __init__(self, plan):
        super().__init__("backup durability could not be confirmed")
        self.plan = plan


@dataclass(frozen=True)
class StoredBackup:
    plan: RestorePlan
    manifest: bytes
    files: dict[str, bytes]


def _validate_budget(max_payload_bytes):
    if type(max_payload_bytes) is not int or max_payload_bytes <= 0:
        raise ValueError("expected a positive backup payload limit")


def _sync(descriptor, plan):
    try:
        os.fsync(descriptor)
    except OSError as error:
        raise BackupPublicationUncertain(plan) from error


def _member_inventory(archive, members):
    inventory = {}
    for member in members:
        digest = new_sha256()
        size = 0
        with archive.open(member) as stream:
            while chunk := stream.read(256 * 1024):
                size += len(chunk)
                digest.update(chunk)
        if size != member.file_size:
            raise BackupConflict("backup archive has a truncated member")
        inventory[member.filename] = (size, digest.hexdigest())
    return inventory


def _read_at(parent_fd, filename, *, expected_identity, expected_manifest_sha256, target_schema_epoch,
             max_payload_bytes, retain_payload):
    try:
        descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise BackupConflict("backup archive could not be opened") from error
    with os.fdopen(descriptor, "rb") as source:
        metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077
                or metadata.st_uid != os.geteuid()
                or metadata.st_size > max_payload_bytes + MAX_METADATA_BYTES):
            raise BackupConflict("backup archive is not a bounded private regular file")
        try:
            with ZipFile(source) as archive:
                members = archive.infolist()
                if (tuple(item.filename for item in members) != ARCHIVE_MEMBERS
                        or any(item.compress_type != ZIP_STORED for item in members)
                        or members[0].file_size > MAX_METADATA_BYTES
                        or sum(item.file_size for item in members[1:]) > max_payload_bytes):
                    raise BackupConflict("backup archive has unexpected members or sizes")
                manifest = archive.read(members[0])
                if retain_payload:
                    files = {item.filename: archive.read(item) for item in members[1:]}
                else:
                    files = None
                    inventory = _member_inventory(archive, members[1:])
        except (BadZipFile, EOFError, RuntimeError, ValueError) as error:
            raise BackupConflict("backup archive could not be verified") from error
        after = os.fstat(descriptor)
        if (metadata.st_size, metadata.st_mtime_ns, metadata.st_mode, metadata.st_uid) != (
            after.st_size, after.st_mtime_ns, after.st_mode, after.st_uid
        ):
            raise BackupConflict("backup archive changed during verification")
        try:
            if files is None:
                plan = _verified_plan(manifest, _inventory(expected_identity, inventory),
                                      expected_identity, expected_manifest_sha256, target_schema_epoch)
            else:
                plan = plan_restore(
                    manifest, files, expected_identity=expected_identity,
                    expected_manifest_sha256=expected_manifest_sha256, target_schema_epoch=target_schema_epoch,
                )
        except ValueError as error:
            raise BackupConflict("backup differs from the independently retained binding") from error
        _sync(descriptor, plan)
        _sync(parent_fd, plan)
        try:
            named = os.stat(filename, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError as error:
            raise BackupConflict("backup destination disappeared during readback") from error
        if (not os.path.samestat(metadata, named)
                or (metadata.st_size, metadata.st_mtime_ns, metadata.st_mode, metadata.st_uid)
                != (named.st_size, named.st_mtime_ns, named.st_mode, named.st_uid)):
            raise BackupConflict("backup destination changed during readback")
        return plan if files is None else StoredBackup(plan, manifest, files)


def recover_backup(path, *, expected_identity, expected_manifest_sha256, target_schema_epoch,
                   max_payload_bytes):
    """Read and sync an exact archive against a separately retained manifest digest."""
    return _recover_backup(path, expected_identity=expected_identity,
                           expected_manifest_sha256=expected_manifest_sha256, target_schema_epoch=target_schema_epoch,
                           max_payload_bytes=max_payload_bytes, retain_payload=True)


def verify_backup(path, *, expected_identity, expected_manifest_sha256, target_schema_epoch,
                  max_payload_bytes):
    """Verify and sync an exact archive with bounded memory for its member payloads."""
    return _recover_backup(path, expected_identity=expected_identity,
                           expected_manifest_sha256=expected_manifest_sha256, target_schema_epoch=target_schema_epoch,
                           max_payload_bytes=max_payload_bytes, retain_payload=False)


def _recover_backup(path, *, expected_identity, expected_manifest_sha256, target_schema_epoch,
                    max_payload_bytes, retain_payload):
    _validate_budget(max_payload_bytes)
    if type(expected_identity) is not BackupIdentity:
        raise ValueError("expected exact backup identity")
    destination = Path(path).absolute()
    parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return _read_at(
            parent_fd, destination.name, expected_identity=expected_identity,
            expected_manifest_sha256=expected_manifest_sha256, target_schema_epoch=target_schema_epoch,
            max_payload_bytes=max_payload_bytes, retain_payload=retain_payload,
        )
    finally:
        os.close(parent_fd)


def publish_backup(path, manifest, files, *, expected_identity, expected_manifest_sha256,
                   max_payload_bytes):
    """Publish exclusively and acknowledge only an exact durable archive."""
    _validate_budget(max_payload_bytes)
    if type(expected_identity) is not BackupIdentity:
        raise ValueError("expected exact backup identity")
    files = dict(files)
    plan = plan_restore(
        manifest, files, expected_identity=expected_identity,
        expected_manifest_sha256=expected_manifest_sha256, target_schema_epoch=expected_identity.schema_epoch,
    )
    if len(manifest) > MAX_METADATA_BYTES or sum(map(len, files.values())) > max_payload_bytes:
        raise BackupConflict("backup payload exceeds the configured limit")

    destination = Path(path).absolute()
    parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    expected = {
        "expected_identity": expected_identity, "expected_manifest_sha256": expected_manifest_sha256,
        "target_schema_epoch": expected_identity.schema_epoch, "max_payload_bytes": max_payload_bytes,
    }
    try:
        observed = _read_at(parent_fd, destination.name, **expected, retain_payload=False)
        if observed is None:
            with NamedTemporaryFile(dir=destination.parent, prefix=".writ-backup-") as staged:
                with ZipFile(staged, "w", compression=ZIP_STORED) as archive:
                    inputs = {MANIFEST: manifest, **files}
                    for name in ARCHIVE_MEMBERS:
                        member = ZipInfo(name)
                        member.create_system = 3
                        member.external_attr = (stat.S_IFREG | 0o600) << 16
                        archive.writestr(member, inputs[name])
                staged.flush()
                os.fsync(staged.fileno())
                try:
                    os.link(staged.name, destination.name, dst_dir_fd=parent_fd, follow_symlinks=False)
                except FileExistsError:
                    pass
            observed = _read_at(parent_fd, destination.name, **expected, retain_payload=False)
        if observed is None:
            raise BackupConflict("backup destination disappeared before readback")
        return plan
    finally:
        os.close(parent_fd)


def capture_durable_backup(path, identity, coordinated_sources, *, max_payload_bytes):
    """Capture under the coordinator lease and publish after the lease confirms."""
    _validate_budget(max_payload_bytes)
    manifest, files = capture_backup(identity, coordinated_sources, max_payload_bytes=max_payload_bytes)
    return publish_backup(
        path, manifest, files, expected_identity=identity, expected_manifest_sha256=sha256(manifest),
        max_payload_bytes=max_payload_bytes,
    )
