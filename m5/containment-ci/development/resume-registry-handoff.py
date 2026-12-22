#!/usr/bin/env python3
"""Repair the retained pin-project-lite candidate and finish the registry handoff."""

import argparse
import json
import os
from pathlib import Path
from runpy import run_path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import tomllib
from urllib.request import urlopen


PROFILES = ("root", "neo4j", "postgres")
NAME = "pin-project-lite"
OLD = "0.2.17"
NEW = "0.2.19"
REPLACEMENT = "f120c8d5021b34abd2f2ffd7ee96687cbcd6c54a3e68d86b6169f4a5cd480ffe"
PREPARATION = run_path(str(Path(__file__).with_name("prepare-crates.py")))
combined_crates = PREPARATION["combined_crates"]
digest = PREPARATION["digest"]


def lock(path):
    return tomllib.loads(path.read_text())


def check_replacement(before, after):
    def without_pin(document, version):
        packages = document["package"]
        [pin] = [package for package in packages if package["name"] == NAME]
        if pin["version"] != version or (version == NEW and pin["checksum"] != REPLACEMENT):
            raise ValueError("unexpected pin-project-lite version or checksum")
        return {**document, "package": [p for p in packages if p is not pin]}

    if without_pin(before, OLD) != without_pin(after, NEW):
        raise ValueError("Cargo changed entries other than pin-project-lite")


def record_path(name):
    lower = name.lower()
    if len(lower) < 3:
        return f"{len(lower)}/{lower}"
    if len(lower) == 3:
        return f"3/{lower[0]}/{lower}"
    return f"{lower[:2]}/{lower[2:4]}/{lower}"


def complete(handoff, previous):
    packages = combined_crates([handoff / profile / "Cargo.lock" for profile in PROFILES])
    versions = {}
    for name, version, checksum in packages:
        archive = previous / "crates" / f"{name}-{version}.crate"
        if digest(archive) != checksum:
            raise ValueError(f"archive differs from the candidate lock: {archive.name}")
        shutil.copyfile(archive, handoff / "crates" / archive.name)
        versions.setdefault(name, []).append((version, checksum))

    problems = []
    for name, selected in sorted(versions.items()):
        relative = record_path(name)
        retained = previous / "index" / relative
        if retained.is_file():
            raw = retained.read_bytes()
        else:
            with urlopen(f"https://index.crates.io/{relative}", timeout=60) as response:
                raw = response.read()
        destination = handoff / "index" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
        records = [json.loads(line) for line in raw.splitlines()]
        for version, checksum in selected:
            matches = [r for r in records if r["name"] == name and r["vers"] == version]
            if len(matches) != 1 or matches[0]["cksum"] != checksum or matches[0]["yanked"]:
                problems.append(f"{name} {version}: missing, yanked, or mismatched canonical record")
    if problems:
        raise ValueError("\n".join(problems))

    files = sorted(path for path in handoff.rglob("*") if path.is_file())
    sums = handoff / "SHA256SUMS"
    sums.write_text("".join(f"{digest(path)}  ./{path.relative_to(handoff).as_posix()}\n" for path in files))
    print(f"Verified {len(packages)} retained canonical archives", flush=True)
    print(f"{digest(sums)}  SHA256SUMS")
    print(handoff)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    previous = args.previous.resolve(strict=True)
    output = args.output.absolute()
    try:
        for tool in ("cargo", "rustc"):
            version = subprocess.check_output([tool, "--version"], text=True)
            if not version.startswith(f"{tool} 1.99.1 "):
                raise ValueError(f"expected {tool} 1.99.1")
        work = previous.parent
        source = work / "source"
        root_lock = previous / "root/Cargo.lock"
        for relative in ("Cargo.lock", "approval/Cargo.toml", "m5/mcp-shim/Cargo.toml"):
            if (source / relative).read_bytes() != (previous / "root" / relative).read_bytes():
                raise ValueError(f"retained source and handoff disagree: {relative}")
        with TemporaryDirectory(prefix="writ-registry-resume-", dir=output.parent) as temporary:
            candidate = Path(temporary) / "source"
            shutil.copytree(source, candidate, symlinks=True)
            environment = dict(os.environ, CARGO_HOME=str(work / "cargo-home"),
                               CARGO_REGISTRIES_CRATES_IO_PROTOCOL="sparse")
            subprocess.run(["cargo", "update", "--manifest-path", str(candidate / "Cargo.toml"),
                            "-p", f"{NAME}@{OLD}", "--precise", NEW], cwd=candidate,
                           env=environment, check=True)
            check_replacement(lock(root_lock), lock(candidate / "Cargo.lock"))
            output.mkdir(mode=0o700)
            for profile in PROFILES:
                shutil.copytree(previous / profile, output / profile)
            shutil.copyfile(candidate / "Cargo.lock", output / "root/Cargo.lock")
            for name in ("source-id", "verified-base.lock"):
                shutil.copyfile(previous / name, output / name)
            (output / "crates").mkdir()
            complete(output, previous)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"registry handoff remains incomplete: {error}\n")


if __name__ == "__main__":
    main()
