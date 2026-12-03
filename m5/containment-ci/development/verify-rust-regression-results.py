#!/usr/bin/env python3
"""Verify a retained exact-source Rust guest regression run without starting a guest."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat


GATES = (
    "format", "lint", "build", "launcher-build", "workspace-tests", "sqlite-crash",
    "sqlite-crash-count", "fs-crash", "fs-crash-count", "fs-property", "fs-property-count",
    "started-run", "started-run-count", "descriptor-limit", "descriptor-limit-count",
    "provision-authority", "provision-authority-count", "provision-manifest",
    "provision-manifest-count", "closure-unit", "adapter-build", "broker-properties",
    "closure", "closure-report", "parity-build", "parity",
)
REPORTS = {
    "broker-properties": "m3-props.json",
    "closure-report": "m3-08-closure.json",
    "parity": "parity.json",
}
REQUIRES = {
    **{gate: gate.removesuffix("-count") for gate in GATES if gate.endswith("-count")},
    "broker-properties": "adapter-build",
    "closure": "adapter-build",
    "closure-report": "closure",
    "parity": "parity-build",
}
PREFLIGHT_SUCCESS = (
    b"Guest sockets: loopback TCP, Unix peer credentials, socketpair timeout and I/O, self pidfd_getfd passed\n"
)
RECORDS = {"source-id", "preflight.log", "gates.tsv", *REPORTS.values(),
           *(gate + ".log" for gate in GATES)}


def read_record(directory, name, limit=None):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode)
                or limit is not None and before.st_size > limit):
            raise ValueError(f"unexpected evidence file type or size: {name}")
        if limit is None:
            checksum = hashlib.sha256()
            remaining = before.st_size
            while remaining and (chunk := stream.read(min(1024 * 1024, remaining))):
                checksum.update(chunk)
                remaining -= len(chunk)
            value = checksum.hexdigest()
        else:
            value = stream.read(limit + 1)
        length = stream.tell()
        after = os.fstat(descriptor)
    if (length != before.st_size or
            (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
        raise ValueError(f"evidence file changed during verification: {name}")
    return value


def verify(path, commit, archive_digest):
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"[0-9a-f]{64}", archive_digest):
        raise ValueError("expected the independently reviewed source commit and archive SHA-256")
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        manifest = read_record(directory, "SHA256SUMS", 8192)
        hashes = {}
        for line in manifest.splitlines():
            entry = re.fullmatch(rb"([0-9a-f]{64})  \./([a-zA-Z0-9_.-]+)", line)
            if entry is None:
                raise ValueError("invalid checksum record")
            digest, name = (item.decode("ascii") for item in entry.groups())
            if name not in RECORDS or name in hashes:
                raise ValueError(f"unexpected or duplicate checksum record: {name}")
            hashes[name] = digest
        if "source-id" not in hashes:
            raise ValueError("checksum manifest omits source identity")

        source = f"verified guest source commit: {commit}\nsource tar SHA-256: {archive_digest}\n".encode("ascii")
        if read_record(directory, "source-id", 512) != source:
            raise ValueError("recorded source differs from the independently reviewed source")
        summary = read_record(directory, "gates.tsv", 8192) if "gates.tsv" in hashes else None
        preflight = read_record(directory, "preflight.log", 65536) if "preflight.log" in hashes else b""
        if not preflight and hashes.keys() - {"source-id", "preflight.log"}:
            raise ValueError("checksum manifest has gate artifacts without a preflight log")
        small_records = {"source-id": source, "gates.tsv": summary, "preflight.log": preflight}
        for name, expected in hashes.items():
            actual = (hashlib.sha256(small_records[name]).hexdigest() if name in small_records
                      else read_record(directory, name))
            if actual != expected:
                raise ValueError(f"checksum mismatch: {name}")
        outcomes = {}
        for line in (summary or b"").splitlines():
            row = re.fullmatch(rb"([a-z-]+)\t(PASS|FAIL|SKIP)", line)
            if row is None:
                raise ValueError("invalid gate result")
            gate, outcome = (item.decode("ascii") for item in row.groups())
            if gate not in GATES or gate in outcomes:
                raise ValueError(f"unexpected or duplicate gate result: {gate}")
            if outcome != "SKIP" and gate + ".log" not in hashes:
                raise ValueError(f"checksum manifest omits the log for {gate}")
            if outcome == "PASS" and gate in REPORTS and REPORTS[gate] not in hashes:
                raise ValueError(f"checksum manifest omits the report for {gate}")
            outcomes[gate] = outcome
        if outcomes and not preflight.endswith(PREFLIGHT_SUCCESS):
            raise ValueError("gate results require a successful preflight log")
        for gate, prerequisite in REQUIRES.items():
            if outcomes.get(gate) in {"PASS", "FAIL"} and outcomes.get(prerequisite) != "PASS":
                raise ValueError(f"{gate} requires recorded success for {prerequisite}")
        return {gate: outcomes.get(gate, "MISSING") for gate in GATES
                if outcomes.get(gate) != "PASS"}
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review_directory", type=Path)
    parser.add_argument("reviewed_commit")
    parser.add_argument("reviewed_source_tar_sha256")
    args = parser.parse_args()
    try:
        pending = verify(args.review_directory, args.reviewed_commit, args.reviewed_source_tar_sha256)
    except (OSError, ValueError) as error:
        parser.exit(2, f"verification failed: {error}\n")
    if pending:
        detail = ", ".join(f"{gate}={outcome}" for gate, outcome in pending.items())
        parser.exit(1, f"Source and file checksums match. Gates without recorded success: {detail}\n")
    print("Source and file checksums match. All expected gates recorded PASS.")


if __name__ == "__main__":
    main()
