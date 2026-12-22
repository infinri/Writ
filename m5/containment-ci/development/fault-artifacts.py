"""Read-only validation of independently approved ordinary and fault artifacts."""
import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile


BINARIES = ("writ-job-launcher", "writ-cgroup-exec")
FAULT_PATHS = tuple("faults/" + binary for binary in BINARIES)
REQUIRED = {"commit.txt", "source.tar", *BINARIES, *FAULT_PATHS}
REFERENCE_SCRIPTS = {"common.sh", "setup.sh", "trial.sh", "trial-launcher.sh", "launch-client.py"}
REFERENCE_PATHS = {"m5/reference-vm/" + name for name in REFERENCE_SCRIPTS}
LINE = re.compile(rb"([0-9a-f]{64}) [ *](?:\./)?([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)")
MAX_MANIFEST = 1024 * 1024
NOFOLLOW = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def protected(info, owner):
    return info.st_uid == owner and not info.st_mode & 0o7022


@contextmanager
def stage_file(root, name, owner):
    with ExitStack() as stack:
        directory = root
        *parents, leaf = name.split("/")
        for part in parents:
            directory = os.open(part, NOFOLLOW | os.O_DIRECTORY, dir_fd=directory)
            stack.callback(os.close, directory)
            if not protected(os.fstat(directory), owner):
                raise ValueError(f"unprotected staging directory for {name}")
        fd = os.open(leaf, NOFOLLOW, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            first = os.fstat(fd)
            if not stat.S_ISREG(first.st_mode) or not protected(first, owner):
                raise ValueError(f"unprotected staging file {name}")
            yield stream, first
            last = os.fstat(fd)
            if (last.st_size, last.st_mtime_ns, last.st_ctime_ns) != (
                first.st_size, first.st_mtime_ns, first.st_ctime_ns
            ):
                raise ValueError(f"staging file changed during verification: {name}")


def parse(raw):
    entries = {}
    for line in raw.splitlines():
        match = LINE.fullmatch(line)
        if match is None:
            raise ValueError("malformed checksum line")
        digest, name = (field.decode("ascii") for field in match.groups())
        if name in entries or any(part in (".", "..") for part in name.split("/")):
            raise ValueError("duplicate or unsafe checksum path")
        entries[name] = digest
    if not REQUIRED | REFERENCE_PATHS <= entries.keys() or "SHA256SUMS" in entries:
        raise ValueError("checksum manifest must separately bind source, trial scripts and both launcher pairs")
    return entries


def check_reference_source(stream, entries):
    selected = set()
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for member in archive:
            if member.name not in REFERENCE_PATHS:
                continue
            if member.name in selected or not member.isfile():
                raise ValueError("expected one regular archive member for " + member.name)
            selected.add(member.name)
            with archive.extractfile(member) as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != entries[member.name]:
                    raise ValueError("staged trial script differs from source archive: " + member.name)
    if selected != REFERENCE_PATHS:
        raise ValueError("source archive lacks required trial scripts")


def verify(stage, approved_commit, approved_manifest):
    if not re.fullmatch("[0-9a-f]{40}", approved_commit):
        raise ValueError("expected the exact reviewed Git SHA")
    if not re.fullmatch("[0-9a-f]{64}", approved_manifest):
        raise ValueError("expected the independently reviewed checksum-manifest SHA-256")
    owner = os.geteuid()
    root = os.open(stage, NOFOLLOW | os.O_DIRECTORY)
    try:
        if not protected(os.fstat(root), owner):
            raise ValueError("unprotected staging directory")
        with stage_file(root, "SHA256SUMS", owner) as (stream, _):
            raw = stream.read(MAX_MANIFEST + 1)
        if len(raw) > MAX_MANIFEST or hashlib.sha256(raw).hexdigest() != approved_manifest:
            raise ValueError("checksum manifest does not match the reviewed digest")
        entries = parse(raw)
        if len({entries[name] for name in BINARIES + FAULT_PATHS}) != 4:
            raise ValueError("ordinary and fault binaries must have distinct role digests")
        for name, expected in entries.items():
            with stage_file(root, name, owner) as (stream, info):
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError(f"checksum mismatch for {name}")
                stream.seek(0)
                if name == "commit.txt" and stream.read(42) != approved_commit.encode("ascii") + b"\n":
                    raise ValueError("staged commit differs from reviewed SHA")
                if name == "source.tar":
                    embedded = subprocess.run(
                        ["/usr/bin/git", "get-tar-commit-id"], stdin=stream, capture_output=True,
                        check=True, timeout=10,
                    ).stdout
                    if embedded != approved_commit.encode("ascii") + b"\n":
                        raise ValueError("archive commit differs from reviewed SHA")
                    stream.seek(0)
                    check_reference_source(stream, entries)
                if name in BINARIES + FAULT_PATHS:
                    header = stream.read(20)
                    if (not info.st_mode & stat.S_IXUSR or len(header) != 20
                            or header[:7] != b"\x7fELF\x02\x01\x01"
                            or header[16:18] not in (b"\x02\0", b"\x03\0") or header[18:20] != b"\x3e\0"):
                        raise ValueError(f"expected protected amd64 executable at {name}")
    finally:
        os.close(root)
    return {
        "contract": "writ-fault-artifacts/1",
        "commit": approved_commit,
        "manifest_sha256": approved_manifest,
        "source_archive_sha256": entries["source.tar"],
        "ordinary": {name: entries[name] for name in BINARIES},
        "fault": {name: entries["faults/" + name] for name in BINARIES},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("reviewed_commit")
    parser.add_argument("reviewed_manifest_sha256")
    args = parser.parse_args()
    record = verify(args.stage, args.reviewed_commit, args.reviewed_manifest_sha256)
    print(json.dumps(record, sort_keys=True))


if __name__ == "__main__":
    main()
