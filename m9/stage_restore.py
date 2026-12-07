"""Stage a bound backup for offline review in a private operator directory."""

import argparse
import os
from pathlib import Path
import stat

from check_backup import BackupCheck
from durable_backup import recover_backup
from durable_restore import stage_backup
from install_fixture import canonical
from restore_preview import project_restore_preview
from restore_workflow import Destination, preview_restore


def _private_parent(path):
    directory = path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
            or directory.st_mode & 0o077):
        raise ValueError("staging directory must be private")
    return directory


def stage(check, destination, path):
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
    progress = stage_backup(path, preview, archive.manifest, archive.files)
    if not os.path.samestat(parent, _private_parent(path)):
        raise ValueError("private staging directory changed during publication")
    return project_restore_preview(progress, current_state=(progress.binding, progress.phase))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("binding", type=Path)
    parser.add_argument("stage", type=Path)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--schema-epoch", type=int, required=True)
    args = parser.parse_args()
    destination = Destination((args.tenant, args.project), args.target, args.schema_epoch)
    try:
        result = stage(BackupCheck.load(args.archive, args.binding), destination, args.stage)
    except (ValueError, OSError):
        parser.exit(1, "Restore staging could not be verified\n")
    print(canonical(result).decode("ascii"), end="")


if __name__ == "__main__":
    main()
