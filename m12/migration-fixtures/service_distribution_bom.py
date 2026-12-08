"""Bind a Linux service executable to reviewed Cargo/link and installed ELF inventories."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from migration_plan import unique_fields
from release_evidence import sha256
from runtime_bom import BOM_LIMIT, _pin, _read_regular
from service_cargo_bom import TRIPLES, prop
from service_runtime_bom import INTERPRETERS


def unpack(raw, digest, *, runtime=False):
    if sha256(raw) != _pin(digest):
        raise ValueError("inventory differs from the reviewed SHA-256")
    doc = json.loads(raw, object_pairs_hook=unique_fields)
    fields = {"bomFormat", "specVersion", "version", "metadata", "components"}
    if runtime:
        fields.add("dependencies")
    if (set(doc) != fields
            or (doc["bomFormat"], doc["specVersion"], doc["version"]) != ("CycloneDX", "1.6", 1)
            or not isinstance(doc["components"], list) or not doc["components"]):
        raise ValueError("unexpected native service inventory")
    props = {}
    for item in doc["metadata"]["properties"]:
        if item["name"] in props:
            raise ValueError("duplicate service inventory property")
        props[item["name"]] = item["value"]
    return doc, props


def distribute(build_raw, runtime_raw, *, binary_sha256, source_commit, target, build_sha256, runtime_sha256):
    if target not in TRIPLES or not re.fullmatch(r"[a-f0-9]{40}", source_commit):
        raise ValueError("expected a supported native service target and exact commit")
    root = {"type": "file", "bom-ref": "writ-serviced", "name": "writ-serviced",
            "hashes": [{"alg": "SHA-256", "content": _pin(binary_sha256)}]}
    build, cargo = unpack(build_raw, build_sha256)
    runtime, elf = unpack(runtime_raw, runtime_sha256, runtime=True)
    if any(doc["metadata"]["component"] != root for doc in (build, runtime)):
        raise ValueError("inventory root differs from the service executable")
    if any(props.get("writ:source:commit") != source_commit for props in (cargo, elf)):
        raise ValueError("service inventory source commit mismatch")
    architecture = target.split("-", 1)[0]
    if (cargo.get("writ:cargo:target") != target or cargo.get("writ:cargo:profile") != "release"
            or elf.get("writ:target:architecture") != architecture
            or elf.get("writ:runtime:coverage") != "installed-service-and-resolved-elf-files"):
        raise ValueError("service inventory target, build profile or coverage mismatch")
    build_ids = [item["bom-ref"] for item in build["components"]]
    files = [item["bom-ref"] for item in runtime["components"]]
    refs = ["writ-serviced", *build_ids, *files]
    if len(set(refs)) != len(refs) or INTERPRETERS[architecture] not in files or "native/sqlite" not in build_ids:
        raise ValueError("ambiguous or incomplete service component references")
    for item in runtime["components"]:
        if (item["type"] != "file" or not item["bom-ref"].startswith("/") or item["name"] != item["bom-ref"]
                or len(item["hashes"]) != 1 or item["hashes"][0]["alg"] != "SHA-256"):
            raise ValueError("unexpected service ELF file identity")
        _pin(item["hashes"][0]["content"])
    file_refs = set(files)
    runtime_refs = {"writ-serviced", *file_refs}
    dependencies = {}
    for row in runtime["dependencies"]:
        ref, children = row["ref"], row["dependsOn"]
        if (ref in dependencies or ref not in runtime_refs or not isinstance(children, list)
                or len(set(children)) != len(children) or not set(children) <= file_refs):
            raise ValueError("unexpected installed runtime dependency edge")
        dependencies[ref] = set(children)
    if set(dependencies) != runtime_refs or INTERPRETERS[architecture] not in dependencies["writ-serviced"]:
        raise ValueError("incomplete runtime dependency graph")
    dependencies["writ-serviced"].add("native/sqlite")
    doc = {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
           "metadata": {"component": root, "properties": [
               *build["metadata"]["properties"], prop("target:architecture", architecture),
               prop("runtime:coverage", elf["writ:runtime:coverage"]),
               prop("inventory:build-sha256", build_sha256), prop("inventory:installed-sha256", runtime_sha256),
           ]},
           "components": build["components"] + runtime["components"],
           "dependencies": [{"ref": ref, "dependsOn": sorted(dependencies[ref])} for ref in sorted(dependencies)]}
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def binary_digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("expected a regular service executable")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(fd)
        if (not os.path.samestat(after, os.stat(path, follow_symlinks=False))
                or (before.st_size, before.st_ctime_ns) != (after.st_size, after.st_ctime_ns)):
            raise ValueError("service executable changed during inventory")
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--target", choices=TRIPLES, required=True)
    parser.add_argument("--build-bom", type=Path, required=True)
    parser.add_argument("--build-sha256", required=True)
    parser.add_argument("--installed-bom", type=Path, required=True)
    parser.add_argument("--installed-sha256", required=True)
    args = parser.parse_args()
    try:
        data = distribute(_read_regular(args.build_bom, BOM_LIMIT), _read_regular(args.installed_bom, BOM_LIMIT),
                          binary_sha256=binary_digest(args.binary), source_commit=args.source_commit, target=args.target,
                          build_sha256=args.build_sha256, runtime_sha256=args.installed_sha256)
        sys.stdout.buffer.write(data)
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(1, f"Invalid service inventory: {error}\n")
