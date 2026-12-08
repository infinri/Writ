"""Stage a bound backup for offline review in a private operator directory."""

import argparse
import os
from pathlib import Path
import stat

from check_backup import BackupCheck
from durable_backup import recover_backup
from durable_restore import recover_staged_restore, stage_backup
from install_fixture import canonical
from restore_preview import project_restore_preview
from restore_workflow import Destination, preview_restore, verify_staged_sqlite


def _private_parent(path):
    directory = path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
            or directory.st_mode & 0o077):
        raise ValueError("staging directory must be private")
    return directory


def stage(check, destination, path, *, verify_only=False, verify_stores=False, ledger_id=None):
    identity = check.identity
    if (destination.scope != (identity.tenant, identity.project)
            or destination.schema_epoch != check.target_schema_epoch):
        raise ValueError("incompatible restore destination")
    parent = _private_parent(path)
    archive = recover_backup(check.archive, expected_identity=identity,
                             expected_manifest_sha256=check.manifest_sha256,
                             target_schema_epoch=destination.schema_epoch,
                             max_payload_bytes=check.max_payload_bytes)
    if archive is None:
        raise ValueError("backup missing")
    preview = preview_restore(archive.manifest, archive.files, expected_identity=identity,
                              expected_manifest_sha256=check.manifest_sha256, destination=destination)
    if not os.path.samestat(parent, _private_parent(path)):
        raise ValueError("private staging directory changed before publication")
    if verify_only or verify_stores or ledger_id is not None:
        progress = recover_staged_restore(path, preview)
        if progress is None:
            return project_restore_preview()
    else:
        progress = stage_backup(path, preview, archive.manifest, archive.files)
    if not os.path.samestat(parent, _private_parent(path)):
        raise ValueError("private staging directory changed during publication")
    result = project_restore_preview(progress, current_state=(progress.binding, progress.phase))
    if verify_stores or ledger_id is not None:
        # Stage readback already established byte equality with the pinned archive.
        valid = verify_staged_sqlite(progress, observed_destination=destination,
                                     raw=archive.manifest, files=archive.files, ledger_id=ledger_id)
        label = "SQLite integrity and foreign keys" if ledger_id is None else "SQLite integrity and scoped workflow snapshot references"
        result["checks"][label] = "Passed" if valid else "Failed"
        if not valid:
            result["status"] = "Staged database integrity check failed"
    return result


def check_staging(check, destination, path, *, verify_stores=False):
    try:
        return stage(check, destination, path, verify_only=True, verify_stores=verify_stores)
    except (ValueError, OSError):
        return project_restore_preview()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("binding", type=Path)
    parser.add_argument("stage", type=Path)
    parser.add_argument("--verify-only", action="store_true", help="Check an existing stage without publishing")
    parser.add_argument("--verify-stores", action="store_true", help="Check both SQLite images in an existing bound stage")
    parser.add_argument("--verify-snapshot-links", metavar="LEDGER_ID",
                        help="Check both images and scoped workflow references against the expected ledger identity")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--schema-epoch", type=int, required=True)
    args = parser.parse_args()
    destination = Destination((args.tenant, args.project), args.target, args.schema_epoch)
    try:
        check = BackupCheck.load(args.archive, args.binding)
        result = stage(check, destination, args.stage, verify_only=args.verify_only, verify_stores=args.verify_stores,
                       ledger_id=args.verify_snapshot_links)
    except (ValueError, OSError):
        if not (args.verify_only or args.verify_stores or args.verify_snapshot_links is not None):
            parser.exit(1, "Restore staging could not be verified\n")
        result = project_restore_preview()
    print(canonical(result).decode("ascii"), end="")
    return int(result["status"] != "Backup staged")


if __name__ == "__main__":
    raise SystemExit(main())
