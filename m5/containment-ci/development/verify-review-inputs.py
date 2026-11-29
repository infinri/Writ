#!/usr/bin/env python3
"""Verify local source and image inputs against an existing M5a attempt binding."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys


CONTROL_DIR = Path(__file__).resolve().parents[1] / "host-supervised"
sys.path.insert(0, str(CONTROL_DIR))

from gate_evidence import check_binding, encode, parse  # noqa: E402
from resolve_facts import digest, verify_archive  # noqa: E402


MANIFEST_PATH = "m5/containment-ci/host-supervised/required-results.json"


def git(checkout, *args):
    return subprocess.check_output(
        ["/usr/bin/git", "--no-replace-objects", "-C", checkout, *args],
        timeout=30,
    )


def verify_inputs(checkout, source_archive, binding_bytes, image=None):
    binding = parse(binding_bytes)
    check_binding(binding)
    if binding_bytes != encode(binding):
        raise ValueError("attempt binding must be canonical")

    source = binding["source_sha"]
    control = binding["control_sha"]
    parents = git(checkout, "show", "-s", "--format=%H %P", source).decode("ascii").split()
    if parents != [source, binding["base_sha"], binding["head_sha"]]:
        raise ValueError("source commit does not bind the approved merge parents")
    if git(checkout, "cat-file", "-t", control).strip() != b"commit":
        raise ValueError("control revision must identify a commit")
    for revision in (source, control):
        object_name = f"{revision}:{MANIFEST_PATH}"
        if (git(checkout, "cat-file", "-t", object_name).strip() != b"blob"
                or not 0 < int(git(checkout, "cat-file", "-s", object_name)) <= 65536):
            raise ValueError(f"invalid manifest object at {revision}")
        manifest = git(checkout, "cat-file", "blob", object_name)
        if hashlib.sha256(manifest).hexdigest() != binding["manifest_sha256"]:
            raise ValueError(f"manifest differs from the binding at {revision}")

    if verify_archive(checkout, source_archive, source) != binding["source_archive_sha256"]:
        raise ValueError("canonical source archive differs from the bound digest")
    if image is not None and digest(image) != binding["image_sha256"]:
        raise ValueError("image digest differs from the binding")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trusted_checkout", type=Path)
    parser.add_argument("source_archive", type=Path)
    parser.add_argument("binding", type=Path)
    parser.add_argument("--image", type=Path)
    args = parser.parse_args()
    try:
        with args.binding.open("rb") as stream:
            verify_inputs(args.trusted_checkout, args.source_archive, stream.read(65537), args.image)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"verification failed: {error}\n")
    inputs = "Source, manifest and image" if args.image is not None else "Source and manifest"
    print(f"{inputs} match the supplied attempt binding.")


if __name__ == "__main__":
    main()
