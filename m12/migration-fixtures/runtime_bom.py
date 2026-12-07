"""Produce a deterministic CycloneDX file inventory for a reviewed curl runtime."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from uuid import NAMESPACE_URL, uuid5

from migration_plan import unique_fields
from release_evidence import sha256


PROFILE_CONTRACT = "writ-glibc-curl-runtime/2"
PROFILE_LIMIT = 65536
BOM_LIMIT = 2 * 1024 * 1024
LIBRARY_ROOT = PurePosixPath("/usr/lib/x86_64-linux-gnu")
SHA256 = re.compile(r"[a-f0-9]{64}")
FILE_NAME = re.compile(r"[A-Za-z0-9_+.-]+")
CREATED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def _pin(value):
    if type(value) is not str or SHA256.fullmatch(value) is None:
        raise ValueError("expected a lowercase SHA-256 digest")
    return value


def _profile(raw, expected_digest):
    if type(raw) is not bytes or not 0 < len(raw) <= PROFILE_LIMIT or sha256(raw) != _pin(expected_digest):
        raise ValueError("runtime profile differs from the reviewed SHA-256")
    profile = json.loads(raw, object_pairs_hook=unique_fields)
    if (type(profile) is not dict or set(profile) != {"contract", "curl_sha256", "ca_sha256", "libraries"}
            or profile["contract"] != PROFILE_CONTRACT
            or raw != (json.dumps(profile, indent=2, sort_keys=True) + "\n").encode("ascii")):
        raise ValueError("invalid canonical curl runtime profile")

    libraries = profile["libraries"]
    if type(libraries) is not dict or not {"interpreter", "libcurl.so.4"} <= libraries.keys():
        raise ValueError("curl runtime profile lacks its loader or libcurl")
    inputs = {
        "./curl": (_pin(profile["curl_sha256"]), "BINARY", ["Staged curl executable"]),
        "./ca.pem": (_pin(profile["ca_sha256"]), "OTHER", ["Staged certificate bundle"]),
    }
    for name, entry in sorted(libraries.items()):
        if (FILE_NAME.fullmatch(name) is None or name in {".", ".."} or type(entry) is not dict
                or set(entry) != {"path", "sha256"} or type(entry["path"]) is not str):
            raise ValueError("invalid distribution runtime dependency")
        path = PurePosixPath(entry["path"])
        if (path.parent != LIBRARY_ROOT or str(path) != entry["path"]
                or FILE_NAME.fullmatch(path.name) is None or path.name in {".", ".."}):
            raise ValueError("expected a canonical distribution runtime path")
        digest = _pin(entry["sha256"])
        item = "./" + str(path).lstrip("/")
        retained, _, roles = inputs.setdefault(item, (digest, "BINARY", []))
        if digest != retained:
            raise ValueError("runtime profile assigns conflicting digests to one file")
        roles.append("Distribution loader" if name == "interpreter" else f"Distribution dependency {name}")
    return inputs


def runtime_bom(raw, *, expected_profile_sha256, source_commit, created):
    """Represent staged inputs and effective load-time files without running them."""
    if type(source_commit) is not str or re.fullmatch(r"[a-f0-9]{40}", source_commit) is None:
        raise ValueError("expected an exact source commit")
    if type(created) is not str or CREATED.fullmatch(created) is None:
        raise ValueError("expected a UTC BOM creation timestamp")
    datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
    inputs = _profile(raw, expected_profile_sha256)
    serial = uuid5(NAMESPACE_URL, f"https://github.com/infinri/Writ/runtime-bom/1/"
                                 f"{source_commit}/{expected_profile_sha256}/{created}")
    files = {}
    for path, (digest, file_type, roles) in sorted(inputs.items()):
        files[path] = {
            "type": "file",
            "bom-ref": f"file-{sha256(path.encode('ascii'))}",
            "name": path,
            "hashes": [{"alg": "SHA-256", "content": digest}],
            "description": ". ".join(roles) + ".",
            "properties": [{"name": "writ:runtime:file-kind", "value": file_type}],
        }
    curl = files.pop("./curl")
    document = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "timestamp": created,
            "component": curl,
            "properties": [
                {"name": "writ:source:commit", "value": source_commit},
                {"name": "writ:runtime:profile-sha256", "value": expected_profile_sha256},
                {"name": "writ:runtime:coverage", "value": "controlled-linux-x86_64-glibc-load-time-and-ca"},
            ],
        },
        "components": list(files.values()),
    }
    return (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _read_regular(path, limit):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise ValueError(f"expected a bounded regular file: {path.name}")
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise ValueError(f"input size changed while reading: {path.name}")
        return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--profile-sha256", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--created", required=True)
    parser.add_argument("--verify", type=Path, metavar="CYCLONEDX_DOCUMENT")
    args = parser.parse_args()
    try:
        expected = runtime_bom(_read_regular(args.profile, PROFILE_LIMIT),
                               expected_profile_sha256=args.profile_sha256, source_commit=args.source_commit,
                               created=args.created)
        if args.verify is None:
            sys.stdout.buffer.write(expected)
        elif _read_regular(args.verify, BOM_LIMIT) != expected:
            raise ValueError("CycloneDX document differs from the reviewed runtime inputs")
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
