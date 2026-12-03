"""Reproducible unsigned BOM for a synthetic Cargo release input."""

from dataclasses import asdict
import json
import re
import tomllib

from release_evidence import Candidate, sha256

CONTRACT = "writ-release-cargo-input-bom-fixture/1"


def cargo_input_bom(candidate, lockfile, *, expected_lock_sha256, toolchain, target):
    """Bind reviewed lockfile bytes and build coordinates to one candidate."""
    if type(candidate) is not Candidate:
        raise ValueError("expected candidate binding")
    if type(lockfile) is not bytes or sha256(lockfile) != expected_lock_sha256:
        raise ValueError("lockfile differs from the reviewed bytes")
    if (type(toolchain) is not str or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", toolchain)
            or type(target) is not str or not re.fullmatch(r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+){2,}", target)):
        raise ValueError("expected an exact toolchain version and target")

    lock = tomllib.loads(lockfile.decode("utf-8"))
    packages = lock.get("package")
    version = lock.get("version")
    if type(version) is not int or version != 4 or type(packages) is not list or not packages:
        raise ValueError("expected a nonempty Cargo lockfile v4")
    entries = {}
    for package in packages:
        if type(package) is not dict:
            raise ValueError("invalid Cargo package")
        name, version = package.get("name"), package.get("version")
        source = package.get("source", "")
        if (type(name) is not str or not name or type(version) is not str or not version
                or type(source) is not str or "source" in package and not source):
            raise ValueError("invalid Cargo package identity")
        checksum = package.get("checksum")
        if checksum is not None and (type(checksum) is not str or not re.fullmatch(r"[0-9a-f]{64}", checksum)):
            raise ValueError("invalid Cargo package checksum")
        if source.startswith(("registry+", "sparse+")):
            if not source.partition("+")[2]:
                raise ValueError("registry package has no source location")
            if checksum is None:
                raise ValueError("registry package has no checksum")
        elif source.startswith("git+"):
            url, separator, commit = source[4:].rpartition("#")
            if not url or not separator or not re.fullmatch(r"[0-9a-f]{40}", commit):
                raise ValueError("git package requires a pinned source commit")
        elif source:
            raise ValueError("unknown Cargo source kind")
        key = (name, version, source)
        if key in entries:
            raise ValueError("duplicate Cargo package identity")
        entries[key] = {
            "name": name, "version": version, "source": source or None, "checksum": checksum,
        }

    manifest = {
        "contract": CONTRACT,
        "candidate": asdict(candidate),
        "lockfile_sha256": expected_lock_sha256,
        "toolchain": toolchain,
        "target": target,
        "packages": [entries[key] for key in sorted(entries)],
    }
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def verify_cargo_input_bom(raw, *, expected_bom_sha256, candidate, lockfile,
                           expected_lock_sha256, toolchain, target):
    """Reproduce the BOM and check independently supplied candidate inputs."""
    if type(raw) is not bytes or sha256(raw) != expected_bom_sha256:
        raise ValueError("BOM differs from the expected digest")
    expected = cargo_input_bom(candidate, lockfile, expected_lock_sha256=expected_lock_sha256,
                               toolchain=toolchain, target=target)
    if raw != expected:
        raise ValueError("BOM differs from the expected candidate inputs")
