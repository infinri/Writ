"""Stage and verify an exact reviewed release bundle in a private local directory."""

import argparse
from contextlib import ExitStack
import ctypes
import errno
import hashlib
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


def _unchanged(before, after):
    return ((before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns))


def _verify_staged(directory, digest, entries=None):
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
                        archive.addfile(_archive_entry(name, metadata.st_size), stream)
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


def stage_release(root, raw, *, expected_package_sha256, bindings, artifacts, lockfile, export):
    """Publish the reviewed package under its digest, or verify an exact retry."""
    if type(raw) is not bytes or sha256(raw) != _pin(expected_package_sha256):
        raise ValueError("package differs from the reviewed digest")
    artifacts = dict(artifacts)
    packet = produce(bindings, artifacts=artifacts, lockfile=lockfile, export=export)
    entries = _package_entries(packet, artifacts["code_artifact"], lockfile)
    if raw != _archive(entries):
        raise ValueError("package differs from the bound release inputs")

    root = Path(root).resolve(strict=True)
    _private_directory(root.lstat())
    destination = root / expected_package_sha256
    try:
        _verify_staged(destination, expected_package_sha256, entries)
    except FileNotFoundError:
        with TemporaryDirectory(prefix=".writ-release-", dir=root) as temporary:
            stage = Path(temporary) / "release"
            stage.mkdir(mode=0o700)
            for name, data in entries:
                with (stage / name).open("xb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fchmod(stream.fileno(), 0o644)
                    os.fsync(stream.fileno())
            _directory_sync(stage)
            try:
                _publish_noreplace(stage, destination)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
            _verify_staged(destination, expected_package_sha256, entries)
    _directory_sync(root)
    return destination


def main():
    parser = argparse.ArgumentParser(description="Verify a staged release against a reviewed archive digest.")
    parser.add_argument("--stage-root", required=True, type=Path)
    parser.add_argument("--package-sha256", required=True)
    args = parser.parse_args()
    try:
        print(verify_staged_release(args.stage_root, expected_package_sha256=args.package_sha256))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
