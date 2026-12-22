#!/usr/bin/env python3
"""Offline verification of the reviewed SR-06 staging inputs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

PINNED_HOST_VERSION = "2.1.318"
ROLES = ("claude", "adapter", "settings_a", "settings_b")
MANIFEST_LIMIT = 64 * 1024


class PreflightError(ValueError):
    """An input does not match the reviewed staging manifest."""


def object_without_duplicates(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise PreflightError("duplicate manifest field")
        result[name] = value
    return result


def hex_value(value, size):
    return isinstance(value, str) and re.fullmatch(rf"[a-f0-9]{{{size}}}", value)


def open_regular(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    source = os.fdopen(descriptor, "rb")
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        source.close()
        raise PreflightError("expected a regular staging file")
    return source


def load_manifest(path):
    with open_regular(path) as source:
        content = source.read(MANIFEST_LIMIT + 1)
    if len(content) > MANIFEST_LIMIT:
        raise PreflightError("manifest exceeds size limit")
    try:
        manifest = json.loads(content, object_pairs_hook=object_without_duplicates)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise PreflightError("invalid manifest JSON") from error
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"version", "source_commit", "claude_code_version", "sha256"}
        or type(manifest["version"]) is not int
        or manifest["version"] != 1
        or not hex_value(manifest["source_commit"], 40)
        or manifest["claude_code_version"] != PINNED_HOST_VERSION
        or not isinstance(manifest["sha256"], dict)
        or set(manifest["sha256"]) != set(ROLES)
        or not all(hex_value(digest, 64) for digest in manifest["sha256"].values())
    ):
        raise PreflightError("invalid manifest contract")
    return manifest


def source_commit(checkout):
    def git(*arguments):
        return subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
             "-C", checkout, *arguments],
            capture_output=True,
            check=True,
            text=True,
            errors="surrogateescape",
            timeout=10,
            env={
                "PATH": os.defpath,
                "LC_ALL": "C",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_OPTIONAL_LOCKS": "0",
            },
        ).stdout.rstrip("\n")

    try:
        root = Path(git("rev-parse", "--show-toplevel")).resolve(strict=True)
        if root != checkout:
            raise PreflightError("expected a clean checkout at its repository root")
        commit = git("rev-parse", "--verify", "HEAD^{commit}")
        tracked = git("ls-files", "-v", "-z")
        if any(not entry.startswith("H ") for entry in tracked.split("\0") if entry):
            raise PreflightError("checkout has unmerged or hidden tracked entries")
        if git("status", "--porcelain=v1", "--untracked-files=normal", "--ignore-submodules=none"):
            raise PreflightError("expected a clean checkout at its repository root")
        if commit != git("rev-parse", "--verify", "HEAD^{commit}"):
            raise PreflightError("checkout commit changed during verification")
        return commit
    except (subprocess.SubprocessError, OSError) as error:
        raise PreflightError("cannot read staged checkout") from error


def file_digest(path):
    def identity(metadata):
        return (
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_size,
            metadata.st_mtime_ns,
            metadata.st_ctime_ns,
        )

    with open_regular(path) as source:
        before = os.fstat(source.fileno())
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        after = os.fstat(source.fileno())
        if identity(before) != identity(after) or identity(after) != identity(path.lstat()):
            raise PreflightError("staging input changed during verification")
        return digest


def verify(manifest_path, checkout, files):
    manifest = load_manifest(manifest_path)
    checkout = checkout.resolve(strict=True)
    commit = source_commit(checkout)
    if commit != manifest["source_commit"]:
        raise PreflightError("checkout commit differs from the reviewed source")
    for name in ROLES:
        try:
            observed = file_digest(files[name])
        except OSError as error:
            raise PreflightError(f"cannot read {name} staging input") from error
        if observed != manifest["sha256"][name]:
            raise PreflightError(f"{name} digest differs from the reviewed input")
    if commit != source_commit(checkout):
        raise PreflightError("checkout commit changed during verification")
    return {
        "staging_inputs": "verified",
        "source_commit": commit,
        "claude_code_version": PINNED_HOST_VERSION,
        "sha256": manifest["sha256"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("checkout", type=Path)
    for name in ROLES:
        parser.add_argument("--" + name.replace("_", "-"), type=Path, required=True)
    args = parser.parse_args()
    try:
        result = verify(
            args.manifest, args.checkout, {name: getattr(args, name) for name in ROLES}
        )
    except PreflightError as error:
        parser.exit(1, f"{error}\n")
    except OSError:
        parser.exit(1, "cannot read staging manifest or checkout\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
