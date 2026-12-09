"""Select the verified software tree in a private offline installation image."""

import fcntl
import json
import os
from pathlib import Path
import secrets
import stat

from assemble_profile import INVENTORY, checked_profile
from assemble_distribution import read_members
from install_inputs import _pin, _private_directory
from migration_plan import identifier, plan_export, unique_fields
from native_distribution_stage import _stage_native
from runtime_bom import BOM_LIMIT, _read_regular


SELECTION = "image-selection.json"


def read_selection(directory):
    try:
        fd = os.open(SELECTION, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_size > 2048):
            raise ValueError("invalid offline image selection")
        record = json.load(stream, object_pairs_hook=unique_fields)
    if (not isinstance(record, dict)
            or record.keys() != {"contract", "profile", "target", "generation", "previous", "package"}
            or record["contract"] != "writ-offline-image/1" or type(record["generation"]) is not int
            or record["generation"] < 1):
        raise ValueError("invalid offline image selection")
    _pin(record["package"])
    if record["previous"] != "empty":
        _pin(record["previous"])
    return record


def select_image(root, files, archive, digest, *, commit, profile, target, previous, generation):
    """A patch and a rollback each advance the generation over one expected prior state."""
    if type(generation) is not int or generation < 0 or (generation == 0) != (previous == "empty"):
        raise ValueError("expected prior image generation and package")
    if previous != "empty":
        _pin(previous)
    if previous == digest:
        raise ValueError("image change requires distinct releases")
    root = Path(root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _private_directory(os.fstat(fd))
        fcntl.flock(fd, fcntl.LOCK_EX)
        prior = read_selection(fd)
        selection = {"contract": "writ-offline-image/1", "profile": profile, "target": target,
                     "generation": generation + 1, "previous": previous, "package": digest}
        if prior != selection:
            state = (prior["generation"], prior["package"], prior["profile"], prior["target"]) if prior else (
                0, "empty", profile, target)
            if state != (generation, previous, profile, target):
                raise ValueError("offline image changed or has a different profile or target")
        staged = _stage_native(root, files, archive, digest, verify_only=True)
        members = read_members(files)
        if INVENTORY not in members:
            raise ValueError("offline image requires a reviewed distribution profile")
        review = _read_regular(staged / INVENTORY, BOM_LIMIT)
        _, selected, _ = checked_profile(review, members[INVENTORY]["sha256"], commit, profile, target)
        if selected != members:
            raise ValueError("staged inventory differs from the reviewed profile")
        if prior != selection:
            temp = ".image-" + secrets.token_hex(16)
            out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            try:
                with os.fdopen(out, "w") as stream:
                    json.dump(selection, stream, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, SELECTION, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(temp, dir_fd=fd)
                except FileNotFoundError:
                    pass
        os.fsync(fd)
        if read_selection(fd) != selection:
            raise ValueError("offline image selection readback failed")
        return staged
    finally:
        os.close(fd)


def migration_preview(args, files):
    """Compare an admitted candidate with the receiver's locked, verified rollback image."""
    scope = {key: identifier(getattr(args, key)) for key in ("tenant", "project")}
    current_files = _read_regular(args.current_files, BOM_LIMIT)
    fd = os.open(args.stage_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _private_directory(os.fstat(fd))
        fcntl.flock(fd, fcntl.LOCK_SH)
        selected = read_selection(fd)
        if (not selected or (selected["package"], selected["generation"], selected["target"], selected["profile"])
                != (args.expected_current, args.expected_generation, args.target, args.profile)
                or args.expected_current == args.sha256):
            raise ValueError("selected rollback image differs from the requested migration baseline")

        def inventory(manifest, archive, digest, expected_commit=None):
            root = _stage_native(args.stage_root, manifest, archive, digest, verify_only=True)
            members = read_members(manifest)
            if INVENTORY not in members:
                raise ValueError("missing installed inventory")
            raw = _read_regular(root / INVENTORY, BOM_LIMIT)
            profile = json.loads(raw, object_pairs_hook=unique_fields)
            if not isinstance(profile, dict) or not isinstance(profile.get("source_commit"), str):
                raise ValueError("missing migration inventory source")
            _, verified, _ = checked_profile(raw, members[INVENTORY]["sha256"], expected_commit or profile["source_commit"],
                                             args.profile, args.target)
            if verified != members:
                raise ValueError("migration inventory differs from the verified package")
            statements = {}
            for owner, component in profile["components"].items():
                for path, metadata in component["members"].items():
                    if path.endswith(".sql"):
                        kind = "data staging" if owner == "migration-statements" else "schema"
                        statements[path] = (kind, metadata["sha256"])
            return statements

        before = inventory(current_files, args.current_archive, selected["package"])
        after = inventory(files, args.archive, args.sha256, args.source_commit)
        changes = []
        for path in sorted(before.keys() | after.keys()):
            if before.get(path) != after.get(path):
                action = "add" if path not in before else "withdraw" if path not in after else "replace"
                changes.append({"statement": path, "kind": (after.get(path) or before[path])[0], "action": action})
        if len(changes) > 100:
            raise ValueError("migration statements exceed the bounded preview")
        data = None
        if args.data_export:
            path, commit, pin = args.data_export
            planned = plan_export(_read_regular(Path(path), BOM_LIMIT), source_commit=commit, source_digest=_pin(pin), **scope)
            dispositions = {}
            for record in planned["records"]:
                action = record["disposition"]
                dispositions[action] = dispositions.get(action, 0) + 1
            data = {"source_sha256": pin, "source_commit": commit, "records": len(planned["records"]),
                    "relationships": len(planned["relationships"]), "dispositions": dispositions}
        return {"contract": "writ-migration-preview/1", "scope": scope, "selection": selected,
                "candidate": args.sha256, "rollback_image": selected["package"], "statement_changes": changes,
                "data_preview": data, "status": "Prepared for installer review"}
    finally:
        os.close(fd)
