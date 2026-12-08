"""Private staging of the native USTAR payload after signed provenance verification."""
import hashlib
import os
from pathlib import Path
import stat
import tarfile

from assemble_distribution import read_members
from install_inputs import _pin, _private_directory
from installed_release import _FileHash, _stage_member, _stage_release, _unchanged
from release_review import _archive_entry


def _consume(archive, metadata, members, digest, stage):
    # The assembly writes sorted USTAR regular files, exact zero padding and
    # two end blocks followed by padding to a tar record boundary.
    archive.seek(0)
    stream = _FileHash(archive)
    for name, entry in sorted(members.items()):
        header = stream.read(tarfile.BLOCKSIZE)
        try:
            item = tarfile.TarInfo.frombuf(header, "ascii", "strict")
        except (tarfile.HeaderError, UnicodeError, ValueError) as error:
            raise ValueError("invalid native archive header") from error
        canonical = _archive_entry(name, item.size)
        canonical.mode = int(entry["mode"], 8)
        if (not 0 <= item.size <= metadata.st_size - archive.tell()
                or header != canonical.tobuf(format=tarfile.USTAR_FORMAT)):
            raise ValueError("unexpected native archive member, type, mode or length")
        member = _FileHash(stream)
        if stage is None:
            remaining = item.size
            while remaining:
                chunk = member.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ValueError("truncated native archive member")
                remaining -= len(chunk)
        else:
            path = stage / name
            _stage_member(path, member, item.size, canonical.mode)
        padding = -item.size % tarfile.BLOCKSIZE
        if member.digest.hexdigest() != entry["sha256"] or stream.read(padding) != bytes(padding):
            raise ValueError("native archive member differs from reviewed bytes")
    ending = 2 * tarfile.BLOCKSIZE
    ending += -(archive.tell() + ending) % tarfile.RECORDSIZE
    if (metadata.st_size - archive.tell() != ending or stream.read(ending) != bytes(ending)
            or stream.digest.hexdigest() != digest or not _unchanged(metadata, os.fstat(archive.fileno()))):
        raise ValueError("native archive differs from the signed digest")


def _inventory(members):
    directories = {"": set()}
    for name in members:
        # Validate the USTAR path before constructing any directories.
        _archive_entry(name, 0).tobuf(format=tarfile.USTAR_FORMAT)
        parent = ""
        parts = name.split("/")
        for part in parts[:-1]:
            directories[parent].add(part)
            parent = f"{parent}/{part}" if parent else part
            directories.setdefault(parent, set())
        directories[parent].add(parts[-1])
    return directories


def _read_tree(root, members, directories, *, flush=False):
    seen = {}

    def visit(directory, prefix):
        before = os.fstat(directory)
        _private_directory(before)
        if stat.S_IMODE(before.st_mode) != 0o700 or set(os.listdir(directory)) != directories[prefix]:
            raise ValueError("staged native directory mode or inventory differs")
        for name in directories[prefix]:
            path = f"{prefix}/{name}" if prefix else name
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if path in directories:
                if not stat.S_ISDIR(info.st_mode):
                    raise ValueError("staged native directory type differs")
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                try:
                    visit(child, path)
                finally:
                    os.close(child)
            else:
                expected = members[path]
                if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != int(expected["mode"], 8)
                        or info.st_nlink != 1 or info.st_uid != os.geteuid()):
                    raise ValueError("staged native file type, owner or mode differs")
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(fd, "rb") as stream:
                    if (not os.path.samestat(info, os.fstat(fd))
                            or hashlib.file_digest(stream, "sha256").hexdigest() != expected["sha256"]
                            or not _unchanged(info, os.fstat(fd))):
                        raise ValueError("staged native file bytes or identity differ")
            seen[path] = info
            final = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not os.path.samestat(info, final) or not _unchanged(info, final):
                raise ValueError("staged native entry changed during readback")
        if not _unchanged(before, os.fstat(directory)):
            raise ValueError("staged native directory changed during readback")
        if flush:
            os.fsync(directory)

    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        root_info = os.fstat(descriptor)
        visit(descriptor, "")
        for path, prior in seen.items():
            current = os.stat(path, dir_fd=descriptor, follow_symlinks=False)
            if not os.path.samestat(prior, current) or not _unchanged(prior, current):
                raise ValueError("staged native tree changed before verification completed")
        if not os.path.samestat(root_info, root.lstat()) or not _unchanged(root_info, os.fstat(descriptor)):
            raise ValueError("staged native root changed during readback")
    finally:
        os.close(descriptor)


def _stage_native(root, files, package, digest, *, verify_only):
    """Consume a signed delivery manifest and archive into a digest-named private tree."""
    _pin(digest)
    root = Path(root)
    _private_directory(root.lstat())
    members = read_members(files)
    directories = _inventory(members)
    fd = os.open(package, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as archive:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("expected a regular native archive")
        checked = False

        def populate(path):
            nonlocal checked
            # mkdir(parents=True) would apply the process umask to intermediate
            # directories. Create every authenticated directory as owner-private.
            for directory in sorted(directories):
                if directory:
                    (path / directory).mkdir(mode=0o700)
            _consume(archive, metadata, members, digest, path)
            _read_tree(path, members, directories, flush=True)
            checked = True

        def verify(path):
            nonlocal checked
            _read_tree(path, members, directories)
            if not checked:
                _consume(archive, metadata, members, digest, None)
                checked = True

        if verify_only:
            destination = root / digest
            verify(destination)
            return destination
        return _stage_release(root, digest, populate, verify=verify)
