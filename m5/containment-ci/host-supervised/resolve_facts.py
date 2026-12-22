"""Resolve owner-host GitHub facts and hash independently prepared VM inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from gate_evidence import REF, REPO, check_facts, encode


def stream_digest(stream):
    checksum = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        checksum.update(chunk)
    return checksum.hexdigest()


def digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"artifact must be a regular file: {path}")
        checksum = stream_digest(stream)
        length = stream.tell()
        after = os.fstat(stream.fileno())
    if (length != before.st_size or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
        raise ValueError(f"artifact changed while hashing: {path}")
    return checksum


def verify_archive(checkout, source, sha):
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("invalid synthetic SHA")
    with tempfile.TemporaryFile() as canonical:
        subprocess.run(["/usr/bin/git", "--no-replace-objects", "-C", checkout, "archive", "--format=tar", sha],
                       stdout=canonical, check=True, timeout=60)
        canonical.seek(0)
        expected = stream_digest(canonical)
    if digest(source) != expected:
        raise ValueError("source archive bytes differ from the trusted checkout's synthetic SHA")
    return expected


def get(endpoint):
    return json.loads(subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "--method", "GET", f"repos/{REPO}/{endpoint}"],
        timeout=30))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("control_sha")
    parser.add_argument("source_archive", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("--trusted-checkout", type=Path, required=True)
    args = parser.parse_args()
    if not 0 < args.pr < 2**63:
        raise ValueError("invalid PR")
    pr = get(f"pulls/{args.pr}")
    if (pr["state"] != "open" or pr["draft"] or pr["base"]["ref"] != REF.removeprefix("refs/heads/")
            or pr["base"]["repo"]["full_name"] != REPO or pr["head"]["repo"]["full_name"] != REPO):
        raise ValueError("unexpected repository or PR")
    commit = get(f"commits/{pr['merge_commit_sha']}")
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    if commit["sha"] != pr["merge_commit_sha"] or [item["sha"] for item in commit["parents"]] != [base, head]:
        raise ValueError("synthetic merge does not bind the current PR")
    facts = {
        "repo": REPO, "ref": REF, "pr": args.pr, "source_sha": commit["sha"], "base_sha": base,
        "head_sha": head, "control_sha": args.control_sha,
        "source_archive_sha256": verify_archive(args.trusted_checkout, args.source_archive, commit["sha"]),
        "image_sha256": digest(args.image),
        "manifest_sha256": digest(Path(__file__).with_name("required-results.json")),
    }
    check_facts(facts)
    print(encode(facts).decode("ascii"), end="")


if __name__ == "__main__":
    main()
