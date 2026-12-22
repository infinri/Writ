"""Assemble a selected deployment profile and ship its reviewed component and licence inventory."""

import argparse
from contextlib import ExitStack
import json
import os
import re
from pathlib import Path
import sys

from assemble_distribution import assemble, open_member, read_members, write_payload
from installed_release import _ArchiveHash
from migration_plan import unique_fields
from staged_bom import file_inventory_bom
from release_evidence import Candidate, sha256
from runtime_bom import BOM_LIMIT, _pin


INVENTORY = "share/writ/profile.json"


def add_product_bom(root, members, path, created):
    """Inventory the canonical product file set before adding its own SBOM."""
    payload = _ArchiveHash()
    constituents = write_payload(root, json.dumps(members).encode(), payload)
    sbom = file_inventory_bom(constituents, payload.digest.hexdigest(), created)
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    with (root / path).open("xb") as out:
        out.write(sbom)
    members[path] = {"mode": "0644", "sha256": sha256(sbom)}


def checked_profile(raw, expected, commit, profile, target):
    if sha256(raw) != _pin(expected):
        raise ValueError("profile inventory differs from its independent pin")
    Candidate(commit, expected, profile)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}", target):
        raise ValueError("invalid deployment target")
    review = json.loads(raw, object_pairs_hook=unique_fields)
    if (not isinstance(review, dict)
            or review.keys() != {"contract", "source_commit", "profile", "target", "components"}
            or review["contract"] != "writ-distribution-profile/1"
            or (review["source_commit"], review["profile"], review["target"]) != (commit, profile, target)):
        raise ValueError("profile inventory differs from expected source, profile or target")
    components = review["components"]
    if not isinstance(components, dict) or not components:
        raise ValueError("empty component inventory")
    members = {INVENTORY: {"mode": "0644", "sha256": expected}}
    evidence = set()
    boms = set()
    payloads = set()
    for name, record in components.items():
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}", name) or not isinstance(record, dict)
                or record.keys() != {"version", "delivery", "members", "sbom", "licence_materials", "licence_disposition"}
                or not isinstance(record["version"], str) or not record["version"].strip()):
            raise ValueError("incomplete component identity or review")
        paths = record["members"]
        if not isinstance(paths, dict) or paths.keys() & members.keys():
            raise ValueError("ambiguous component file ownership")
        if record["delivery"] == "shipped" and paths:
            payloads.update(paths)
        elif record["delivery"] != "deployment-provided" or paths:
            raise ValueError("expected shipped files or a deployment-provided component")
        if (not isinstance(record["sbom"], str) or not isinstance(record["licence_materials"], list)
                or not record["licence_materials"] or not all(isinstance(v, str) for v in record["licence_materials"])):
            raise ValueError("component lacks inventory or licence materials")
        if not isinstance(record["licence_disposition"], str) or not record["licence_disposition"].strip():
            raise ValueError("component lacks a reviewed licence disposition")
        boms.add(record["sbom"])
        evidence.update([record["sbom"], *record["licence_materials"]])
        members.update(paths)
    if not payloads or not evidence <= payloads:
        raise ValueError("component SBOM or licence evidence is absent from the delivery")
    # Reuse the member path, mode, digest and file/directory collision checks.
    files = (json.dumps(members, sort_keys=True, indent=2) + "\n").encode()
    read_members(files)
    return files, members, boms


def assemble_profile(root, destination, *, expected, commit, profile, target):
    with ExitStack() as opened:
        directory = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        opened.callback(os.close, directory)
        raw = open_member(opened, directory, INVENTORY).read(BOM_LIMIT + 1)
        if len(raw) > BOM_LIMIT:
            raise ValueError("profile inventory exceeds the review limit")
        files, members, boms = checked_profile(raw, expected, commit, profile, target)
        for path in sorted(boms):
            with ExitStack() as inputs:
                data = open_member(inputs, directory, path).read(BOM_LIMIT + 1)
            if len(data) > BOM_LIMIT or sha256(data) != members[path]["sha256"]:
                raise ValueError("component SBOM differs from its reviewed bytes")
            bom = json.loads(data, object_pairs_hook=unique_fields)
            if (not isinstance(bom, dict) or bom.get("bomFormat") != "CycloneDX"
                    or bom.get("specVersion") != "1.6" or not isinstance(bom.get("metadata"), dict)
                    or not isinstance(bom["metadata"].get("component"), dict) or not bom["metadata"]["component"].get("name")):
                raise ValueError("expected a component CycloneDX 1.6 inventory")
    assemble(root, files, destination)
    return files


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--inventory-sha256", required=True)
    cli.add_argument("--source-commit", required=True)
    cli.add_argument("--profile", choices=("local", "enterprise"), required=True)
    cli.add_argument("--target", required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    try:
        files = assemble_profile(args.root, args.output, expected=args.inventory_sha256,
                                 commit=args.source_commit, profile=args.profile, target=args.target)
        sys.stdout.buffer.write(files)
    except (OSError, TypeError, ValueError) as ex:
        cli.exit(1, f"Profile assembly refused: {ex}\n")


if __name__ == "__main__":
    main()
