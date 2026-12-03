#!/usr/bin/env python3
"""Record both isolated Dalek candidate graphs and advisory verdicts for owner review."""

import argparse
import hashlib
from pathlib import Path
import re
import subprocess

from check_dependencies import locked, osv, resolved_graph


def record(workspace: Path, output: Path) -> bool:
    lock = workspace / "Cargo.lock"
    lock_bytes = lock.read_bytes()
    packages = locked(lock)
    if any(pkg["source"] != "registry+https://github.com/rust-lang/crates.io-index"
           or not re.fullmatch(r"[0-9a-f]{64}", pkg.get("checksum", "")) for pkg in packages):
        raise ValueError("candidate must contain only crates.io registry dependencies with checksums")
    dalek = [(pkg["name"], pkg["version"]) for pkg in packages
             if pkg["name"] in {"curve25519-dalek", "ed25519-dalek"}]
    curves = [version for name, version in dalek if name == "curve25519-dalek"]
    if len(dalek) != 2 or ("ed25519-dalek", "3.0.0") not in dalek or len(curves) != 1:
        raise ValueError("expected one Ed25519 3.0.0 and one Curve25519 release")
    curve = curves[0].split(".")
    if len(curve) != 3 or not all(part.isascii() and part.isdecimal() for part in curve):
        raise ValueError("expected a stable Curve25519 release")
    if tuple(map(int, curve)) < (5, 1, 0) or curve[0] != "5":
        raise ValueError("expected Curve25519 5.1.0 or later within major 5")

    graph = resolved_graph(workspace)
    output.mkdir()
    (output / "Cargo.lock").write_bytes(lock_bytes)
    (output / "resolved-graph.json").write_bytes(graph)
    (output / "fingerprints.txt").write_text(
        f"{hashlib.sha256(lock_bytes).hexdigest()}  Cargo.lock\n"
        f"{hashlib.sha256(graph).hexdigest()}  resolved-graph.json\n"
    )
    findings = osv(packages, receipt=output / "osv")
    print(f"{workspace.name}: {len(packages)} locked registry packages, OSV findings {findings}")
    return not findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path, help="source checkout containing both candidate locks")
    parser.add_argument("output", type=Path, help="new directory for the review evidence")
    args = parser.parse_args()
    root = args.candidate.resolve()
    args.output.mkdir()
    revision = subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"])
    status = subprocess.check_output(["git", "-C", root, "status", "--porcelain"])
    (args.output / "source-id").write_bytes(revision)
    if status:
        parser.error("candidate source checkout must be clean")
    verdicts = []
    for lab in ("publication", "management"):
        try:
            verdicts.append(record(root / "m6" / lab, args.output / lab))
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f"{lab}: {error}")
            verdicts.append(False)
    return 0 if all(verdicts) else 1


if __name__ == "__main__":
    raise SystemExit(main())
