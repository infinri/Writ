"""Stage and verify an exact reviewed release bundle in a private local directory."""

import ctypes
import errno
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory

from release_evidence import sha256
from release_review import _archive, _package_entries, _pin, produce


def _private_directory(path):
    metadata = path.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or metadata.st_mode & 0o077):
        raise ValueError("expected a private release directory owned by the staging user")


def _verify_files(directory, entries):
    _private_directory(directory)
    if {member.name for member in directory.iterdir()} != {name for name, _ in entries}:
        raise ValueError("staged release file inventory differs from the reviewed package")
    for name, expected in entries:
        path = directory / name
        metadata = path.lstat()
        if (not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o644
                or metadata.st_uid != os.geteuid() or metadata.st_nlink != 1
                or metadata.st_size != len(expected) or path.read_bytes() != expected):
            raise ValueError(f"staged release file differs from the reviewed package: {name}")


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
    _private_directory(root)
    destination = root / expected_package_sha256
    try:
        _verify_files(destination, entries)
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
            _verify_files(destination, entries)
    _directory_sync(root)
    return destination
