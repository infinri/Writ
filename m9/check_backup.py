"""Verify an offline Control Center backup against an independently retained binding."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat

from backup_fixture import BackupIdentity
from durable_backup import BackupConflict, BackupPublicationUncertain, recover_backup
from install_fixture import canonical
from operations_fixture import unique_fields


CONTRACT = "writ-m9-backup-check/1"
BINDING_CONTRACT = "writ-m9-backup-binding/1"
MAX_BINDING_BYTES = 8192
IDENTITY_FIELDS = {"tenant", "project", "source_revision", "generation", "schema_epoch"}


@dataclass(frozen=True)
class BackupCheck:
    archive: Path
    identity: BackupIdentity
    manifest_sha256: str
    target_schema_epoch: int
    max_payload_bytes: int

    @classmethod
    def load(cls, archive, binding_path):
        """Use the exact binding provided independently by the operator."""
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(binding_path, flags), "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077):
                raise ValueError("backup binding must be a private regular file")
            raw = source.read(MAX_BINDING_BYTES + 1)
            after = os.fstat(source.fileno())
            if (len(raw) > MAX_BINDING_BYTES or len(raw) != info.st_size
                    or (info.st_ctime_ns, info.st_mtime_ns) != (after.st_ctime_ns, after.st_mtime_ns)):
                raise ValueError("backup binding exceeded its size limit or changed during read")
        try:
            value = json.loads(raw.decode("ascii"), object_pairs_hook=unique_fields)
        except RecursionError as error:
            raise ValueError("backup binding is too deeply nested") from error
        if (type(value) is not dict or set(value) != {
            "contract", "identity", "manifest_sha256", "target_schema_epoch", "max_payload_bytes",
        } or value["contract"] != BINDING_CONTRACT
                or type(value["identity"]) is not dict or set(value["identity"]) != IDENTITY_FIELDS
                or type(value["manifest_sha256"]) is not str
                or not re.fullmatch(r"[a-f0-9]{64}", value["manifest_sha256"])
                or any(type(value[key]) is not int or value[key] < 1
                       for key in ("target_schema_epoch", "max_payload_bytes"))):
            raise ValueError("invalid backup binding")
        return cls(Path(archive).absolute(), BackupIdentity(**value["identity"]),
                   value["manifest_sha256"], value["target_schema_epoch"], value["max_payload_bytes"])

    def check(self):
        """Read the archive afresh and return only bounded operational statuses."""
        try:
            observed = recover_backup(
                self.archive, expected_identity=self.identity,
                expected_manifest_sha256=self.manifest_sha256, target_schema_epoch=self.target_schema_epoch,
                max_payload_bytes=self.max_payload_bytes,
            )
            diagnostic = "archive-missing" if observed is None else None
        except BackupPublicationUncertain:
            diagnostic = "durability-unconfirmed"
        except BackupConflict:
            diagnostic = "archive-conflict"
        except OSError:
            diagnostic = "archive-unreadable"
        return {
            "contract": CONTRACT,
            "status": "verified" if diagnostic is None else "unavailable",
            "diagnostic": diagnostic,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("binding", type=Path)
    args = parser.parse_args()
    try:
        backup = BackupCheck.load(args.archive, args.binding)
    except (OSError, ValueError):
        parser.exit(2, "Invalid backup binding\n")
    result = backup.check()
    print(canonical(result).decode("ascii"), end="")
    return int(result["diagnostic"] is not None)


if __name__ == "__main__":
    raise SystemExit(main())
