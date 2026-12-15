"""Attribute the native operators to their build units, resolved ELF files and corresponding sources."""

import argparse
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
from tempfile import NamedTemporaryFile
import tomllib

from installed_release import _directory_sync
from migration_plan import unique_fields
from python_operator_runtime import installed_inputs
from python_stdlib import MEMBER as PYTHON_INVENTORY
from release_evidence import sha256
from runtime_bom import BOM_LIMIT, _read_regular
from service_cargo_bom import NATIVE_INPUTS, TRIPLES, VENDORED_PATH
from service_cargo_notices import add, ARCHIVE_LIMIT, REGISTRY, NOTICE
from service_distribution_bom import binary_digest
from service_platform_notices import distribution_notices, property_value, system_link_inputs
from service_runtime_bom import component, runtime_inventory

OPERATORS = ("writ-approval-server", "writ-legacy-approval-lookup", "writ-policy-compile", "writ-manage-local")


def encoded(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode()


def service_indexes(path, expected, commit, target):
    if binary_digest(path) != expected:
        raise ValueError("service notice archive differs from the verified build")
    with tarfile.open(path, "r:") as archive:
        def index(name):
            entries = [m for m in archive.getmembers() if m.name == name]
            if len(entries) != 1 or not entries[0].isfile() or entries[0].size > BOM_LIMIT:
                raise ValueError("unexpected service notice index")
            with archive.extractfile(entries[0]) as src:
                return json.loads(src.read(), object_pairs_hook=unique_fields)
        cargo, platform = index("index.json"), index("platform/index.json")
    if (cargo["source_commit"] != commit or platform["source_commit"] != commit
            or platform["target"] != target or cargo["build_bom_sha256"] != platform["build_bom_sha256"]):
        raise ValueError("service licence source or target differs")
    return {p["package"]: p for p in cargo["packages"]}, platform


def record_crate(tar, dirs, name, version, digest):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", version):
        raise ValueError("unexpected registry package identity")
    stem = name + "-" + version
    file = stem + ".crate"
    candidate = next((d / file for d in dirs if (d / file).is_file()), None)
    if candidate is None:
        raise ValueError(f"missing locked source {file}")
    raw = _read_regular(candidate, ARCHIVE_LIMIT)
    if sha256(raw) != digest:
        raise ValueError("operator crate archive differs from its source lock")
    with tarfile.open(fileobj=BytesIO(raw), mode="r:gz") as crate:
        manifests = [m for m in crate if m.name == stem + "/Cargo.toml"]
        if len(manifests) != 1 or not manifests[0].isfile() or manifests[0].size > BOM_LIMIT:
            raise ValueError("operator source does not have an unambiguous package manifest")
        with crate.extractfile(manifests[0]) as f:
            package = tomllib.load(f)["package"]
        license_file = package.get("license-file")
        if (package["name"] != name or package["version"] != version
                or not (package.get("license") or license_file)):
            raise ValueError("incomplete operator crate licence declaration")
        notices = {}
        for member in crate.getmembers():
            path = PurePosixPath(member.name)
            if not member.isfile() or not (NOTICE.fullmatch(path.name) or member.name == f"{stem}/{license_file}"):
                continue
            if (str(path) != member.name or path.parts[0] != stem or ".." in path.parts or member.size > BOM_LIMIT
                    or member.name in notices):
                raise ValueError("invalid source licence path")
            with crate.extractfile(member) as f:
                data = f.read()
            notices[member.name] = sha256(data)
            add(tar, "notices/" + member.name, data)
        if license_file and f"{stem}/{license_file}" not in notices:
            raise ValueError("declared licence file missing from the authenticated crate")
    add(tar, "sources/" + file, raw)
    return {"source_sha256": digest, "license": package.get("license"), "license_file": license_file,
            "archive_notices": notices}


def checked_lock(repo, commit, target, compiler, binary, digest, build):
    meta = build["metadata"]
    if (meta["component"] != {"name": binary, "bom-ref": binary, "type": "file",
                              "hashes": [{"alg": "SHA-256", "content": digest}]}
            or property_value(meta, "writ:source:commit") != commit
            or property_value(meta, "writ:cargo:target") != target
            or property_value(meta, "writ:cargo:rustc") != compiler
            or property_value(meta, "writ:cargo:profile") != "release"):
        raise ValueError("operator build, binary, source or target differs")
    lockfile = NATIVE_INPUTS[binary][1]
    lock = subprocess.check_output(["git", "show", commit + ":" + lockfile], cwd=repo)
    if sha256(lock) != property_value(meta, "writ:cargo:lock-sha256"):
        raise ValueError("operator build does not match the independent source lock")
    locked = {(p["name"], p["version"]): p["checksum"] for p in tomllib.loads(lock.decode())["package"]
              if p.get("source") == REGISTRY}
    return lockfile, sha256(lock), locked


def include_elf_notices(out, runtime, shared, runtime_files, distribution_packages, emitted):
    extra = []
    for item in runtime["components"]:
        ref = item["bom-ref"]
        value = item["hashes"][0]["content"]
        if ref in shared:
            if shared[ref]["sha256"] != value:
                raise ValueError("operator and service runtime resolve different bytes")
        elif ref in runtime_files:
            if runtime_files[ref]["sha256"] != value:
                raise ValueError("operator runtime file changed during attribution")
        else:
            extra.append(item)
    if extra:
        files, owners = distribution_notices({"components": extra})
        for name, data in files.items():
            if name in emitted:
                if emitted[name] != sha256(data):
                    raise ValueError("conflicting distribution licence material")
            else:
                add(out, name, data)
                emitted[name] = sha256(data)
        runtime_files.update(owners["elf_inputs"])
        distribution_packages.update(owners["packages"])


def bundle(repo, commit, target, binaries, evidence, notices_pin, crate_dirs, destination):
    service, platform = service_indexes(evidence / "service-cargo-notices.tar", notices_pin, commit, target)
    service_build = _read_regular(evidence / "service.cdx.json", BOM_LIMIT)
    if sha256(service_build) != platform["build_bom_sha256"]:
        raise ValueError("service build differs from the shared platform notice input")
    service_parts = json.loads(service_build, object_pairs_hook=unique_fields)["components"]
    service_sqlite, = [part for part in service_parts if part["bom-ref"] == "native/sqlite"]
    shared_link_inputs = {part["bom-ref"] for part in service_parts if part["bom-ref"].startswith("link-input/")}
    emitted = dict(platform["files"])
    distribution_packages = {}
    runtime_files = {}
    link_files = {}
    link_packages = {}
    packages = {}
    reports = {}
    sysroot = Path(subprocess.check_output(["rustc", "--print", "target-libdir", "--target", target], text=True).strip())
    compiler = subprocess.check_output(["rustc", "-vV"], text=True).strip()
    if compiler != platform["rustc"]:
        raise ValueError("operator and service platform notices use different Rust builds")
    with NamedTemporaryFile(dir=destination.parent) as staged:
        with tarfile.open(fileobj=staged, mode="w|", format=tarfile.PAX_FORMAT) as out:
            for binary in OPERATORS:
                path = evidence / binary / (binary + ".cdx.json")
                raw = _read_regular(path, BOM_LIMIT)
                build = json.loads(raw, object_pairs_hook=unique_fields)
                digest = binary_digest(binaries / binary)
                lockfile, lock_sha, locked = checked_lock(repo, commit, target, compiler, binary, digest, build)
                for item in build["components"]:
                    ref = item["bom-ref"]
                    if ref.startswith(REGISTRY + "#"):
                        name, version = item["name"], item["version"]
                        checksum = locked[(name, version)]
                        if (property_value(item, "writ:cargo:crate-sha256") != checksum
                                or property_value(item, "writ:cargo:source") != REGISTRY
                                or ref != f"{REGISTRY}#{name}@{version}"):
                            raise ValueError("operator build package differs from its authenticated source")
                        purl = f"pkg:cargo/{name}@{version}"
                        if purl in packages:
                            if packages[purl]["source_sha256"] != checksum:
                                raise ValueError("shared operators disagree about a source checksum")
                        elif purl in service:
                            if service[purl]["source_sha256"] != checksum:
                                raise ValueError("shared service and operator source differs")
                            packages[purl] = {"source_sha256": checksum, "service_package": purl}
                        else:
                            packages[purl] = record_crate(out, crate_dirs, name, version, checksum)
                    elif ref.startswith(VENDORED_PATH + "#"):
                        version = item["version"]
                        purl = "pkg:generic/writ/serde_with@" + version.replace("+", "%2B")
                        shared = service[purl]
                        if (lockfile != "Cargo.lock" or item["name"] != "serde_with"
                                or ref != f"{VENDORED_PATH}#serde_with@{version}"
                                or property_value(item, "writ:vendored:path") != VENDORED_PATH
                                or property_value(item, "writ:cargo:tree-sha256") != shared["tree_sha256"]):
                            raise ValueError("operator derivative differs from the service source")
                        packages[purl] = {"source_sha256": shared["source_sha256"], "service_package": purl}
                    elif ref.startswith("rust-sysroot/"):
                        name = ref.removeprefix("rust-sysroot/")
                        if not re.fullmatch(r"lib[A-Za-z0-9_]+-[0-9a-f]+\.rlib", name):
                            raise ValueError("unexpected Rust library identity")
                        if item["hashes"] != [{"alg": "SHA-256", "content": binary_digest(sysroot / name)}]:
                            raise ValueError("operator sysroot differs from the shared Rust notices")
                    elif ref == "native/sqlite":
                        if (property_value(item, "writ:sqlite:source-id") != property_value(service_sqlite, "writ:sqlite:source-id")
                                or item["hashes"] != service_sqlite["hashes"]
                                or property_value(item, "writ:sqlite:object-sha256") != property_value(service_sqlite, "writ:sqlite:object-sha256")):
                            raise ValueError("operator SQLite object differs from the shared service notices")
                    elif not (ref.startswith(("workspace/", "system-link/")) or ref in shared_link_inputs):
                        raise ValueError("unattributed operator link component: " + ref)
                include_elf_notices(out, system_link_inputs(build), platform["system_link"]["elf_inputs"],
                                    link_files, link_packages, emitted)
                add(out, "build/" + binary + ".cdx.json", raw)
                runtime = runtime_inventory(binaries / binary, target.split("-", 1)[0], commit, digest, binary_name=binary)
                include_elf_notices(out, runtime, platform["distribution"]["elf_inputs"], runtime_files, distribution_packages, emitted)
                add(out, "runtime/" + binary + ".cdx.json", encoded(runtime))
                reports[binary] = {"binary_sha256": digest, "lock_path": lockfile, "lock_sha256": lock_sha,
                                   "build_sha256": sha256(raw), "runtime_sha256": sha256(encoded(runtime))}
            # Recovery uses the distribution's openssl CMS executable as a
            # separate process with the built-in default provider and no config.
            verification_tools = {}
            for name in ("openssl", "gpg"):
                executable = Path("/usr/bin") / name
                digest = binary_digest(executable)
                runtime = runtime_inventory(executable, target.split("-", 1)[0], commit, digest, binary_name=name)
                include_elf_notices(out, {"components": [component(str(executable), executable), *runtime["components"]]},
                                    platform["distribution"]["elf_inputs"], runtime_files, distribution_packages, emitted)
                raw = encoded(runtime)
                add(out, "runtime/" + name + ".cdx.json", raw)
                verification_tools[name] = {"executable": str(executable), "sha256": digest, "inventory_sha256": sha256(raw)}
            recovery_crypto = {**verification_tools["openssl"], "provider": "default", "config": "/dev/null"}
            python, supplied, python_files = installed_inputs(repo, commit, target)
            files, owners = distribution_notices({"components": [
                {"bom-ref": path, "name": path, "hashes": [{"alg": "SHA-256", "content": digest}]}
                for path, digest in sorted(python_files.items())
            ]}, batch=True)
            for name, data in files.items():
                if name in emitted:
                    if emitted[name] != sha256(data):
                        raise ValueError("system Python and native package licences differ")
                else:
                    add(out, name, data)
                    emitted[name] = sha256(data)
            observed = {path for command in python["commands"].values() for path in command["system_files"]}
            supplied.update(source_commit=commit, target=target, files=owners["elf_inputs"],
                            packages=owners["packages"], notices={name: sha256(data) for name, data in files.items()})
            raw = encoded(supplied)
            add(out, PYTHON_INVENTORY, raw)
            python.update(files={path: owners["elf_inputs"][path] for path in sorted(observed)},
                          packages=owners["packages"], supplied={"path": PYTHON_INVENTORY, "sha256": sha256(raw)})
            add(out, "index.json", encoded({"source_commit": commit, "target": target,
                "service_notices_sha256": notices_pin, "operators": reports, "packages": packages,
                "system_python": python, "recovery_crypto": recovery_crypto, "release_verifier": verification_tools["gpg"], "additional_system_link": {"elf_inputs": link_files, "packages": link_packages},
                "additional_runtime": {"elf_inputs": runtime_files, "packages": distribution_packages}}))
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, destination)
        _directory_sync(destination.parent)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repo", type=Path, default=Path.cwd())
    cli.add_argument("--source-commit", required=True)
    cli.add_argument("--target", required=True, choices=TRIPLES)
    cli.add_argument("--binaries", required=True, type=Path)
    cli.add_argument("--evidence", required=True, type=Path)
    cli.add_argument("--service-notices-sha256", required=True)
    cli.add_argument("--crate-dir", required=True, type=Path, action="append")
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    try:
        bundle(args.repo, args.source_commit, args.target, args.binaries, args.evidence,
               args.service_notices_sha256, args.crate_dir, args.output)
    except (KeyError, ValueError, OSError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        cli.exit(1, f"Cannot attribute native operators: {exc}\n")
