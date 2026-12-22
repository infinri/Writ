"""Publish binary PostgreSQL COPY inputs for one independently pinned SQLite snapshot."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import io
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import tarfile
from tempfile import TemporaryFile

from sqlite_preflight import inspect_source, json_bytes


def add_member(archive, name, data, size):
    member = tarfile.TarInfo(name)
    member.size = size
    member.mode = 0o600
    archive.addfile(member, data)


@contextmanager
def staging_file(directory):
    name = ".writ-copy-" + secrets.token_hex(16)
    fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w+b") as stream:
            yield name, stream
    finally:
        os.unlink(name, dir_fd=directory)


def publish_private_archive(destination, write_archive):
    """Publish an owner-private archive or recover an identical publication."""
    parent = destination.parent
    parent_fd = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        directory = os.fstat(parent_fd)
        if directory.st_uid != os.geteuid() or directory.st_mode & 0o077:
            raise ValueError("COPY archive requires an owner-private destination directory")
        with staging_file(parent_fd) as (name, output):
            write_archive(output)
            output.flush()
            os.fsync(output.fileno())
            output.seek(0)
            digest = hashlib.file_digest(output, "sha256").hexdigest()
            fcntl.flock(parent_fd, fcntl.LOCK_EX)
            if not os.path.samestat(directory, parent.stat(follow_symlinks=False)):
                raise ValueError("COPY destination directory changed")
            try:
                os.link(name, destination.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd, follow_symlinks=False)
                published = os.fstat(output.fileno())
            except FileExistsError:
                fd = os.open(destination.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
                with os.fdopen(fd, "rb") as prior:
                    published = os.fstat(fd)
                    if (not stat.S_ISREG(published.st_mode) or published.st_uid != os.geteuid()
                            or published.st_mode & 0o077 or published.st_size != os.fstat(output.fileno()).st_size
                            or hashlib.file_digest(prior, "sha256").hexdigest() != digest):
                        raise ValueError("existing COPY archive differs from verified snapshot")
                    os.fsync(fd)
                    after = os.fstat(fd)
                    if (published.st_size, published.st_mtime_ns, published.st_ctime_ns) != (
                        after.st_size, after.st_mtime_ns, after.st_ctime_ns
                    ):
                        raise ValueError("existing COPY archive changed during verification")
            os.fsync(parent_fd)
            if (not os.path.samestat(published, os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False))
                    or not os.path.samestat(directory, parent.stat(follow_symlinks=False))):
                raise ValueError("COPY archive identity changed during publication")
            return digest
    finally:
        os.close(parent_fd)


def publish(source, destination, expected_rows):
    """Return the archive digest after exclusive publication or exact interrupted-run recovery."""
    if not re.fullmatch("[0-9a-f]{64}", expected_rows):
        raise ValueError("invalid source commitment")

    def write_archive(output):
        with tarfile.open(fileobj=output, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
            @contextmanager
            def sink(table, names, kinds):
                with TemporaryFile() as data:
                    yield data
                    size = data.tell()
                    data.seek(0)
                    add_member(archive, f"tables/{table}.copy", data, size)

            census = inspect_source(source, postgres=True, copy_sink=sink)
            if census["source_rows_sha256"] != expected_rows:
                raise ValueError("source snapshot differs from independent commitment")
            manifest = json_bytes(census)
            add_member(archive, "manifest.json", io.BytesIO(manifest), len(manifest))

    return publish_private_archive(destination, write_archive)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--expected-source-rows", required=True)
    args = parser.parse_args()
    try:
        print(publish(args.source, args.destination, args.expected_source_rows))
    except (OSError, ValueError, sqlite3.Error, tarfile.TarError):
        parser.exit(1, "SQLite COPY archive could not be verified and published\n")


if __name__ == "__main__":
    main()
