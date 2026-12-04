"""Produce or verify unsigned release packages and migration review packets."""

import argparse
from io import BytesIO
import json
from pathlib import Path
import re
import sys
import tarfile

from migration_plan import exact_fields, plan_export, unique_fields
from release_bom import cargo_input_bom
from release_evidence import CATEGORIES, Candidate, inventory, sha256


CONTRACT = "writ-release-migration-review-fixture/1"
PACKAGE_NAMES = (
    "Cargo.lock", "cargo-input-bom.json", "code-artifact", "release-evidence.json", "review-packet.sha256",
)


def _json(raw):
    return json.loads(raw, object_pairs_hook=unique_fields)


def _canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _pin(value):
    if type(value) is not str or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("expected a lowercase SHA-256 digest")
    return value


def produce(bindings, *, artifacts, lockfile, export):
    """Bind source, profile, artifacts, Cargo inputs and the exact scoped V1 export."""
    expected = _json(bindings)
    exact_fields(expected, {"candidate", "cargo", "migration", "artifact_sha256"})
    exact_fields(expected["candidate"], {"source_commit", "build_sha256", "profile"})
    exact_fields(expected["cargo"], {"lock_sha256", "toolchain", "target"})
    exact_fields(expected["migration"], {"source_commit", "source_sha256", "tenant", "project"})
    expected_artifacts = expected["artifact_sha256"]
    exact_fields(expected_artifacts, set(CATEGORIES))
    candidate = Candidate(**expected["candidate"])
    release = _json(inventory(candidate, artifacts))
    for artifact in release["artifacts"]:
        category = artifact["category"]
        if artifact["sha256"] != _pin(expected_artifacts[category]):
            raise ValueError(f"{category} differs from the reviewed bytes")

    cargo = expected["cargo"]
    bom = cargo_input_bom(candidate, lockfile, expected_lock_sha256=_pin(cargo["lock_sha256"]),
                          toolchain=cargo["toolchain"], target=cargo["target"])
    migration = expected["migration"]
    plan = plan_export(export, source_commit=migration["source_commit"],
                       source_digest=_pin(migration["source_sha256"]),
                       tenant=migration["tenant"], project=migration["project"])
    return _canonical({
        "contract": CONTRACT,
        "binding_sha256": sha256(bindings),
        "release_evidence": release,
        "cargo_input_bom": _json(bom),
        "migration_plan": plan,
    })


def verify(packet, *, expected_packet_sha256, bindings, artifacts, lockfile, export):
    """Reproduce a reviewed packet from the independently supplied input bindings."""
    if type(packet) is not bytes or sha256(packet) != _pin(expected_packet_sha256):
        raise ValueError("packet differs from the reviewed digest")
    expected = produce(bindings, artifacts=artifacts, lockfile=lockfile, export=export)
    if packet != expected:
        raise ValueError("packet differs from the bound release or migration inputs")


def package(bindings, *, artifacts, lockfile, export):
    """Package the pinned build and release metadata as a deterministic USTAR archive."""
    artifacts = dict(artifacts)
    packet = produce(bindings, artifacts=artifacts, lockfile=lockfile, export=export)
    return _archive(_package_entries(packet, artifacts["code_artifact"], lockfile))


def _package_entries(packet, build, lockfile):
    reviewed = _json(packet)
    return tuple(zip(PACKAGE_NAMES, (
        lockfile,
        _canonical(reviewed["cargo_input_bom"]),
        build,
        _canonical(reviewed["release_evidence"]),
        (sha256(packet) + "\n").encode("ascii"),
    ), strict=True))


def _archive_entry(name, size):
    entry = tarfile.TarInfo(name)
    entry.mode = 0o644
    entry.size = size
    return entry


def _archive(entries):
    output = BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, raw in entries:
            archive.addfile(_archive_entry(name, len(raw)), BytesIO(raw))
    return output.getvalue()


def verify_package(raw, *, expected_package_sha256, bindings, artifacts, lockfile, export):
    """Verify the reviewed archive digest and reproduce all package bytes."""
    if type(raw) is not bytes or sha256(raw) != _pin(expected_package_sha256):
        raise ValueError("package differs from the reviewed digest")
    if raw != package(bindings, artifacts=artifacts, lockfile=lockfile, export=export):
        raise ValueError("package differs from the bound release inputs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bindings", required=True, type=Path)
    parser.add_argument("--artifacts", required=True, type=Path,
                        help="directory containing one file named for each evidence category")
    parser.add_argument("--lockfile", required=True, type=Path)
    parser.add_argument("--export", required=True, type=Path)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("produce")
    checker = modes.add_parser("verify")
    checker.add_argument("--packet", required=True, type=Path)
    checker.add_argument("--packet-sha256", required=True)
    modes.add_parser("package")
    package_checker = modes.add_parser("verify-package")
    package_checker.add_argument("--package", required=True, type=Path)
    package_checker.add_argument("--package-sha256", required=True)
    stager = modes.add_parser("stage-package", help="stage the reviewed bundle in a private directory")
    stager.add_argument("--package", required=True, type=Path)
    stager.add_argument("--package-sha256", required=True)
    stager.add_argument("--stage-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        paths = {path.name: path for path in args.artifacts.iterdir()}
        if paths.keys() != set(CATEGORIES) or any(
            path.is_symlink() or not path.is_file() for path in paths.values()
        ):
            raise ValueError("expected one regular file per review evidence category")
        artifacts = {name: path.read_bytes() for name, path in paths.items()}
        inputs = {
            "bindings": args.bindings.read_bytes(),
            "artifacts": artifacts,
            "lockfile": args.lockfile.read_bytes(),
            "export": args.export.read_bytes(),
        }
        if args.mode == "verify":
            verify(args.packet.read_bytes(), expected_packet_sha256=args.packet_sha256, **inputs)
        elif args.mode == "verify-package":
            verify_package(args.package.read_bytes(), expected_package_sha256=args.package_sha256, **inputs)
        elif args.mode == "stage-package":
            from installed_release import stage_release

            destination = stage_release(args.stage_root, args.package.read_bytes(),
                                        expected_package_sha256=args.package_sha256, **inputs)
            print(destination)
        elif args.mode == "package":
            sys.stdout.buffer.write(package(**inputs))
        else:
            print(produce(**inputs).decode("ascii"), end="")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
