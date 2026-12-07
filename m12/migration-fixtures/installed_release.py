"""Stage and verify an exact reviewed release bundle in a private local directory."""

import argparse
from contextlib import ExitStack
import ctypes
import errno
import hashlib
from io import BytesIO
import os
from pathlib import Path
import stat
import sys
import tarfile
from tempfile import TemporaryDirectory

from release_evidence import sha256
from release_review import PACKAGE_NAMES, _archive, _archive_entry, _package_entries, _pin, produce


def _private_directory(metadata):
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or metadata.st_mode & 0o077):
        raise ValueError("expected a private release directory owned by the staging user")


class _ArchiveHash:
    def __init__(self):
        self.digest = hashlib.sha256()

    def write(self, data):
        self.digest.update(data)
        return len(data)


class _FileHash:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size):
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def _unchanged(before, after):
    return ((before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns))


def _verify_staged(directory, digest, entries=None, *, file_digests=None):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        before = os.fstat(descriptor)
        _private_directory(before)
        if set(os.listdir(descriptor)) != set(PACKAGE_NAMES):
            raise ValueError("staged release file inventory differs from the reviewed package")

        with ExitStack() as resources:
            staged = {}
            for name in PACKAGE_NAMES:
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
                except OSError as error:
                    if error.errno == errno.ELOOP:
                        raise ValueError(f"staged release file has invalid metadata: {name}") from error
                    raise
                stream = resources.enter_context(os.fdopen(fd, "rb"))
                metadata = os.fstat(stream.fileno())
                if (not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o644
                        or metadata.st_uid != os.geteuid() or metadata.st_nlink != 1):
                    raise ValueError(f"staged release file has invalid metadata: {name}")
                staged[name] = (stream, metadata)
            if entries is None:
                hashed = _ArchiveHash()
                with tarfile.open(fileobj=hashed, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
                    for name, (stream, metadata) in staged.items():
                        entry = _archive_entry(name, metadata.st_size)
                        if file_digests is None:
                            archive.addfile(entry, stream)
                        else:
                            member = _FileHash(stream)
                            archive.addfile(entry, member)
                            file_digests[name] = (member.digest.hexdigest(), metadata.st_size)
                if hashed.digest.hexdigest() != digest:
                    raise ValueError("staged release bytes differ from the reviewed package")
            else:
                for name, expected in entries:
                    stream, metadata = staged[name]
                    if metadata.st_size != len(expected) or stream.read(len(expected) + 1) != expected:
                        raise ValueError(f"staged release file differs from the reviewed package: {name}")
            for name, (stream, metadata) in staged.items():
                if not _unchanged(metadata, os.fstat(stream.fileno())):
                    raise ValueError(f"staged release file changed during verification: {name}")
            current = directory.lstat()
            if not os.path.samestat(before, current) or not _unchanged(before, current):
                raise ValueError("staged release directory changed during verification")
    finally:
        os.close(descriptor)


def verify_staged_release(root, *, expected_package_sha256):
    """Verify the canonical archive represented by a staged directory without writing it."""
    digest = _pin(expected_package_sha256)
    root = Path(root).resolve(strict=True)
    _private_directory(root.lstat())
    directory = root / digest
    _verify_staged(directory, digest)
    return directory


def staged_release_files(root, *, expected_package_sha256):
    """Return file digests and sizes from the verified staging descriptors."""
    digest = _pin(expected_package_sha256)
    root = Path(root).resolve(strict=True)
    _private_directory(root.lstat())
    files = {}
    _verify_staged(root / digest, digest, file_digests=files)
    return files


def _directory_sync(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish_noreplace(source, destination):
    """Publish a directory atomically while preserving any existing entry."""
    libc = ctypes.CDLL(None, use_errno=True)
    source_name, destination_name = os.fsencode(source), os.fsencode(destination)
    try:
        if sys.platform == "linux":
            at_fdcwd = -100
            rename_noreplace = 1
            rename = libc.renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            rename.restype = ctypes.c_int
            status = rename(at_fdcwd, source_name, at_fdcwd, destination_name, rename_noreplace)
        elif sys.platform == "darwin":
            rename_excl = 4
            rename = libc.renamex_np
            rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            rename.restype = ctypes.c_int
            status = rename(source_name, destination_name, rename_excl)
        else:
            raise OSError(errno.ENOTSUP, "atomic no-replace directory publication is unavailable")
    except AttributeError as error:
        raise OSError(errno.ENOTSUP, "atomic no-replace directory publication is unavailable") from error
    if status != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), source, None, destination)


def _stage_member(path, source, length):
    with path.open("xb") as stream:
        tarfile.copyfileobj(source, stream, length)
        stream.flush()
        os.fchmod(stream.fileno(), 0o644)
        os.fsync(stream.fileno())


def _stage_release(root, digest, populate, *, entries=None):
    root = Path(root).resolve(strict=True)
    _private_directory(root.lstat())
    destination = root / digest
    try:
        _verify_staged(destination, digest, entries)
    except FileNotFoundError:
        with TemporaryDirectory(prefix=".writ-release-", dir=root) as temporary:
            stage = Path(temporary) / "release"
            stage.mkdir(mode=0o700)
            populate(stage)
            _directory_sync(stage)
            try:
                _publish_noreplace(stage, destination)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
            _verify_staged(destination, digest, entries)
    _directory_sync(root)
    return destination


def stage_release(root, raw, *, expected_package_sha256, bindings, artifacts, lockfile, export):
    """Publish the reviewed package under its digest, or verify an exact retry."""
    if type(raw) is not bytes or sha256(raw) != _pin(expected_package_sha256):
        raise ValueError("package differs from the reviewed digest")
    artifacts = dict(artifacts)
    packet = produce(bindings, artifacts=artifacts, lockfile=lockfile, export=export)
    entries = _package_entries(packet, artifacts["code_artifact"], lockfile)
    if raw != _archive(entries):
        raise ValueError("package differs from the bound release inputs")

    def populate(stage):
        for name, data in entries:
            _stage_member(stage / name, BytesIO(data), len(data))

    return _stage_release(root, expected_package_sha256, populate, entries=entries)


def _stage_archive_members(stage, archive, archive_size):
    """Consume only the five canonical regular-file headers in their fixed order."""
    for name in PACKAGE_NAMES:
        header = archive.read(tarfile.BLOCKSIZE)
        try:
            item = tarfile.TarInfo.frombuf(header, "ascii", "strict")
        except (tarfile.HeaderError, UnicodeError) as error:
            raise ValueError(f"invalid reviewed package header: {name}") from error
        if not 0 < item.size <= archive_size - archive.tell():
            raise ValueError(f"invalid reviewed package member size: {name}")
        expected = _archive_entry(name, item.size).tobuf(format=tarfile.USTAR_FORMAT)
        if header != expected:
            raise ValueError(f"noncanonical reviewed package header: {name}")
        _stage_member(stage / name, archive, item.size)
        padding = -item.size % tarfile.BLOCKSIZE
        if archive.read(padding) != bytes(padding):
            raise ValueError(f"invalid reviewed package padding: {name}")


def stage_reviewed_archive(root, package, *, expected_package_sha256):
    """Stage an archive authenticated by its independently reviewed digest."""
    digest = _pin(expected_package_sha256)
    descriptor = os.open(package, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as archive:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_size == 0
                or before.st_size % tarfile.RECORDSIZE):
            raise ValueError("expected a regular canonical release archive")
        if hashlib.file_digest(archive, "sha256").hexdigest() != digest or not _unchanged(
            before, os.fstat(descriptor)
        ):
            raise ValueError("package differs from the reviewed digest")

        def populate(stage):
            archive.seek(0)
            _stage_archive_members(stage, archive, before.st_size)
            if not _unchanged(before, os.fstat(descriptor)):
                raise ValueError("package changed while staging")
            _verify_staged(stage, digest)

        return _stage_release(root, digest, populate)


def main():
    parser = argparse.ArgumentParser(description="Stage or verify a release against a reviewed archive digest.")
    parser.add_argument("--stage-root", required=True, type=Path)
    parser.add_argument("--package-sha256", required=True)
    parser.add_argument("--stage-archive", type=Path, metavar="REVIEWED_ARCHIVE")
    args = parser.parse_args()
    try:
        if args.stage_archive is None:
            destination = verify_staged_release(args.stage_root, expected_package_sha256=args.package_sha256)
        else:
            destination = stage_reviewed_archive(
                args.stage_root, args.stage_archive, expected_package_sha256=args.package_sha256,
            )
        print(destination)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
