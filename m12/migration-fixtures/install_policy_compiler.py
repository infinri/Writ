"""Install or roll back an independently pinned advisory compiler in a private user directory."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import stat

from installed_release import _private_directory
from release_review import _pin


NAME = "writ-policy-compile"


def current_digest(directory):
    try:
        fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o500
                or info.st_uid != os.geteuid() or info.st_nlink != 1):
            raise ValueError("unexpected installed compiler metadata")
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install(root, binary, *, expected_sha256, expected_current):
    """Replace only the reviewed prior bytes; the same operation restores a prior package."""
    _pin(expected_sha256)
    if expected_current is not None:
        _pin(expected_current)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _private_directory(os.fstat(directory))
        fcntl.flock(directory, fcntl.LOCK_EX)
        current = current_digest(directory)
        if current == expected_sha256:
            os.fsync(directory)
            return current
        if current != expected_current:
            raise ValueError("installed compiler differs from expected prior package")
        stage = ".compiler-" + secrets.token_hex(16)
        incoming = os.open(binary, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(incoming, "rb") as source:
            if not stat.S_ISREG(os.fstat(incoming).st_mode):
                raise ValueError("expected a regular compiler executable")
            fd = os.open(stage, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "w+b") as target:
                    shutil.copyfileobj(source, target)
                    target.seek(0)
                    if hashlib.file_digest(target, "sha256").hexdigest() != expected_sha256:
                        raise ValueError("compiler bytes differ from the reviewed digest")
                    os.fchmod(fd, 0o500)
                    os.fsync(fd)
                os.replace(stage, NAME, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
                if current_digest(directory) != expected_sha256:
                    raise ValueError("installed compiler readback differs from the reviewed digest")
            finally:
                try:
                    os.unlink(stage, dir_fd=directory)
                except FileNotFoundError:
                    pass
        return expected_sha256
    finally:
        os.close(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--expected-current", required=True, help="SHA-256 of the current compiler, or 'empty'")
    args = parser.parse_args()
    try:
        digest = install(args.root, args.binary, expected_sha256=args.sha256,
                         expected_current=None if args.expected_current == "empty" else args.expected_current)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"name": NAME, "sha256": digest}, sort_keys=True))
