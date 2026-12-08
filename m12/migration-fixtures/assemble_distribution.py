"""Assemble a reproducible unsigned product payload from a reviewed delivery file list."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile
from tempfile import NamedTemporaryFile

from installed_release import _ArchiveHash, _FileHash, _directory_sync, _unchanged
from migration_plan import unique_fields
from release_review import _archive_entry, _pin
from staged_bom import file_inventory_bom


def read_members(raw):
    members = json.loads(raw, object_pairs_hook=unique_fields)
    if type(members) is not dict or not members:
        raise ValueError("expected a nonempty delivery file list")
    for path, entry in members.items():
        parts = path.split("/")
        if any(not re.fullmatch(r"[A-Za-z0-9_.+-]+", p) or p in (".", "..") for p in parts):
            raise ValueError(f"invalid delivery path: {path!r}")
        if any("/".join(parts[:i]) in members for i in range(1, len(parts))):
            raise ValueError(f"file also used as a directory: {path}")
        if type(entry) is not dict or entry.keys() != {"sha256", "mode"} or entry["mode"] not in ("0644", "0755"):
            raise ValueError(f"invalid delivery mode or digest record: {path}")
        _pin(entry["sha256"])
    return members


def open_member(opened, root, path):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    parts = path.split("/")
    directory = root
    for component in parts[:-1]:
        directory = os.open(component, flags | os.O_DIRECTORY, dir_fd=directory)
        opened.callback(os.close, directory)
    fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
    source = opened.enter_context(os.fdopen(fd, "rb"))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise ValueError(f"expected a regular delivery file: {path}")
    return source


def add_member(archive, root, path, entry):
    with ExitStack() as opened:
        source = open_member(opened, root, path)
        before = os.fstat(source.fileno())
        member = _archive_entry(path, before.st_size)
        member.mode = int(entry["mode"], 8)
        stream = _FileHash(source)
        archive.addfile(member, stream)
        if stream.digest.hexdigest() != entry["sha256"] or not _unchanged(before, os.fstat(source.fileno())):
            raise ValueError(f"delivery file changed or differs from its reviewed digest: {path}")

        return entry["sha256"], before.st_size


def write_payload(root, reviewed_list, output):
    members = read_members(reviewed_list)
    # Keep the root descriptor open. Every nested path is opened relative to
    # its parent descriptor without traversing a symbolic link.
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with tarfile.open(fileobj=output, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
            return {path: add_member(archive, root_fd, path, entry) for path, entry in sorted(members.items())}
    finally:
        os.close(root_fd)


def assemble(root, reviewed_list, destination):
    with NamedTemporaryFile(dir=destination.parent) as output:
        write_payload(root, reviewed_list, output)
        output.flush()
        os.fsync(output.fileno())
        os.link(output.name, destination)
        _directory_sync(destination.parent)


def inventory(root, reviewed_list, expected_digest, created):
    hashed = _ArchiveHash()
    members = write_payload(root, reviewed_list, hashed)
    if hashed.digest.hexdigest() != _pin(expected_digest):
        raise ValueError("reconstructed distribution differs from the reviewed archive")
    return file_inventory_bom(members, expected_digest, created)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--files", required=True, type=Path, help="independently reviewed paths, SHA-256s and modes")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="new archive path")
    mode.add_argument("--inventory-for", metavar="SHA256", help="emit file SBOM for the pinned payload")
    parser.add_argument("--created", help="UTC SBOM timestamp")
    args = parser.parse_args()
    try:
        if args.output:
            if args.created:
                parser.error("--created applies only to --inventory-for")
            assemble(args.root, args.files.read_bytes(), args.output)
        else:
            sys.stdout.buffer.write(inventory(args.root, args.files.read_bytes(), args.inventory_for, args.created))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
