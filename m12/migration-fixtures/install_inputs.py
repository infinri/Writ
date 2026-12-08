"""Input checks shared by the shipped compiler installer and release review tooling."""

import hashlib
import os
import re
import stat


def _private_directory(metadata):
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or metadata.st_mode & 0o077):
        raise ValueError("expected a private release directory owned by the staging user")


def _pin(value):
    if type(value) is not str or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("expected a lowercase SHA-256 digest")
    return value


def binary_digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("expected a regular service executable")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(fd)
        if (not os.path.samestat(after, os.stat(path, follow_symlinks=False))
                or (before.st_size, before.st_ctime_ns) != (after.st_size, after.st_ctime_ns)):
            raise ValueError("service executable changed during inventory")
    return digest
