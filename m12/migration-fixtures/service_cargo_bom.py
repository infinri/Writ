"""Capture Cargo build units and linker evidence for one native Linux service executable."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib

from service_runtime_bom import component

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "kernel/tools"))
from check_deps import vendored_tree_sha256

VENDORED_PATH = "vendor/serde_with"


TRIPLES = {"x86_64-unknown-linux-gnu": 62, "aarch64-unknown-linux-gnu": 183}


def prop(name, value):
    return {"name": "writ:" + name, "value": value}


def output(cmd, repo, env=None):
    return subprocess.check_output(cmd, cwd=repo, env=env, text=True, encoding="utf-8")


def allocated_sections(section_headers):
    """GNU readelf -SW lists the final binary's SHF_ALLOC output sections."""
    names = set()
    for line in section_headers.splitlines():
        row = re.match(r"^\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+(?:[0-9a-fA-F]+\s+){4}([A-Za-z]+)\s+", line)
        if row and "A" in row[2]:
            names.add(row[1])
    if ".text" not in names:
        raise ValueError("missing allocated ELF section table")
    return names


def mapped_inputs(lines, sections, base):
    """Find retained archives and installed system objects contributing to allocated sections."""
    system_objects = set()
    retained = {}
    first = next(lines, "").strip()
    lld = first.split() == ["VMA", "LMA", "Size", "Align", "Out", "In", "Symbol"]
    in_map = lld
    selected = False
    for line in lines:
        if not in_map:
            in_map = line.strip() == "Linker script and memory map"
            continue
        if lld:
            section = re.fullmatch(r"\s*[0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+\d+ (\.\S+)\s*", line)
            row = re.fullmatch(r"\s*[0-9a-f]+\s+[0-9a-f]+\s+([0-9a-f]+)\s+\d+\s+(.+?\.(?:rlib|a|o))(?:\(([^)]+)\))?:\(.+\)\s*", line)
        else:
            section = re.match(r"^(\.\S+)(?:\s|$)", line)
            row = re.fullmatch(r"\s+(?:\.\S+\s+)?0x[0-9a-f]+\s+0x([0-9a-f]+)\s+(.+?\.(?:rlib|a|o))(?:\(([^)]+)\))?\s*", line)
        if section:
            selected = section.group(1) in sections
        elif selected and row and int(row.group(1), 16):
            location, member = row.group(2, 3)
            if member is not None:
                retained.setdefault((base / location).resolve(), set()).add(member)
            elif location.endswith(".o"):
                obj = (base / location).resolve()
                if obj.is_relative_to("/usr/lib") or obj.is_relative_to("/lib"):
                    system_objects.add(obj)
    if not in_map or not retained:
        raise ValueError("expected a GNU ld or LLVM lld map with retained archive contributions")
    return retained, system_objects


def sqlite_component(rlib, mapped_members, native_lib, header):
    """Identify the amalgamation object that actually contributed to the linked service."""
    if "sqlite3.o" not in mapped_members:
        raise ValueError("link map does not attest the bundled SQLite object")

    def object_bytes(archive):
        members = subprocess.check_output(["ar", "t", archive], text=True).splitlines()
        if members.count("sqlite3.o") != 1:
            raise ValueError("expected exactly one sqlite3.o in each SQLite input")
        return subprocess.check_output(["ar", "p", archive, "sqlite3.o"])

    linked = object_bytes(rlib)
    if not linked or linked != object_bytes(native_lib):
        raise ValueError("linked SQLite object differs from configured native archive")
    declarations = header.read_text()
    version = re.findall(r'^#define SQLITE_VERSION\s+"([0-9.]+)"$', declarations, re.MULTILINE)
    source = re.findall(r'^#define SQLITE_SOURCE_ID\s+"([^"]+)"$', declarations, re.MULTILINE)
    if len(version) != 1 or len(source) != 1 or any(
        value.encode("ascii") + b"\0" not in linked for value in (version[0], source[0])
    ):
        raise ValueError("linked SQLite object differs from the configured header identity")
    record = component("native/sqlite", native_lib)
    record.update(type="library", name="SQLite", version=version[0])
    record["properties"] = [prop("sqlite:source-id", source[0]),
                            prop("sqlite:object-sha256", hashlib.sha256(linked).hexdigest()),
                            prop("sqlite:retained-member", "sqlite3.o")]
    return record


def package_identity(artifact, repo, lock):
    source, version = artifact["package_id"].rsplit("#", 1)
    version = version.rsplit("@", 1)[-1]
    manifest = Path(artifact["manifest_path"])
    with manifest.open("rb") as stream:
        name = tomllib.load(stream)["package"]["name"]
    entry_source = None if source.startswith("path+") else source
    entry = lock[name, version, entry_source]
    if entry_source is None and name == "serde_with":
        review = json.loads((repo / "approval/deps-allowlist.json").read_bytes())["packages"][name]
        origin = manifest.parent.relative_to(repo).as_posix()
        if (origin != VENDORED_PATH or review["vendored"]["path"] != origin
                or review["version"] != version or vendored_tree_sha256(manifest.parent) != review["checksum"]):
            raise ValueError("native build differs from the reviewed serde_with derivative")
        pins = [prop("cargo:tree-sha256", review["checksum"]),
                *(prop("vendored:" + key, value) for key, value in review["vendored"].items())]
    elif entry_source is None:
        origin = "workspace/" + manifest.parent.relative_to(repo).as_posix()
        pins = [prop("cargo:workspace-path", origin)]
    else:
        origin = source
        pins = [prop("cargo:source", source), prop("cargo:crate-sha256", entry["checksum"])]
    return name, version, f"{origin}#{name}@{version}", pins


def inventory(repo, lock_bytes, messages, link_map, tree, triple, profile, commit, compiler, sysroot_lib,
              *, binary_name="writ-serviced", manifest="service/Cargo.toml"):
    if not messages or messages[-1] != {"reason": "build-finished", "success": True}:
        raise ValueError("missing successful Cargo build completion")
    artifacts = [m for m in messages if m.get("reason") == "compiler-artifact"]
    bins = [m for m in artifacts if m.get("executable") and m["target"]["kind"] == ["bin"]
            and m["target"]["name"] == binary_name and Path(m["manifest_path"]) == repo / manifest]
    if len(bins) != 1 or bins[0]["fresh"]:
        raise ValueError("expected a fresh final service link")
    binary = Path(bins[0]["executable"]).resolve()
    if binary.parent.parent.name != triple or binary.name != binary_name:
        raise ValueError("native executable differs from the explicit Cargo target")
    with binary.open("rb") as f:
        header = f.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != TRIPLES[triple]:
        raise ValueError("ELF architecture mismatch")
    lock = {(p["name"], p["version"], p.get("source")): p for p in tomllib.loads(lock_bytes.decode())["package"]}
    with link_map.open() as stream:
        retained, system_objects = mapped_inputs(iter(stream), allocated_sections(output(["readelf", "-SW", str(binary)], repo)), repo)
    packages = {}
    sqlite = None
    matched = set()
    for a in artifacts:
        name, version, key, pins = package_identity(a, repo, lock)
        if key not in packages:
            packages[key] = ({"type": "library", "bom-ref": key, "name": name, "version": version}, pins, set())
        _, _, units = packages[key]
        kind = a["target"]["kind"]
        files = {Path(f).resolve() for f in a["filenames"]}
        if kind == ["custom-build"] or kind == ["proc-macro"]:
            role = "build-script" if kind == ["custom-build"] else "proc-macro"
        elif files & retained.keys():
            matched.update(files & retained.keys())
            if name == "libsqlite3-sys":
                (rlib,) = files & retained.keys()
                native_lib = Path(os.environ["SQLITE3_LIB_DIR"]) / "libsqlite3.a"
                header = Path(os.environ["SQLITE3_INCLUDE_DIR"]) / "sqlite3.h"
                sqlite = sqlite_component(rlib, retained[rlib], native_lib, header)
            role = "retained-archive-allocated-section"
        elif all(f.is_relative_to(binary.parent) for f in files):
            role = "target-build-unit"
        elif all(f.is_relative_to(binary.parent.parent.parent) for f in files):
            role = "host-build-unit"
        else:
            raise ValueError("unexpected Cargo artifact location")
        units.add(json.dumps({"target": a["target"]["name"], "kind": kind, "role": role,
                              "features": sorted(a["features"])}, sort_keys=True, separators=(",", ":")))
    if not matched:
        raise ValueError("link map has no matching Cargo archive")
    if sqlite is None and any(record["name"] == "libsqlite3-sys" for record, _, _ in packages.values()):
        raise ValueError("missing static SQLite attribution for the service")
    components = [] if sqlite is None else [sqlite]
    for key in sorted(packages):
        record, pins, units = packages[key]
        record["properties"] = pins + [prop("cargo:unit", unit) for unit in sorted(units)]
        components.append(record)
    for path in sorted(retained.keys() - matched):
        if path.is_relative_to("/usr/lib") or path.is_relative_to("/lib"):
            system_objects.add(path)
            continue
        if path.parent == sysroot_lib:
            record = component("rust-sysroot/" + path.name, path)
            record["properties"] = [prop("cargo:coverage", "sysroot archive with mapped allocated sections")]
            components.append(record)
        else:
            record = component(path.name, path)
            digest = record["hashes"][0]["content"]
            record["bom-ref"] = f"link-input/{digest}/{path.name}"
            record["properties"] = [prop("cargo:coverage", "additional archive with mapped allocated sections")]
            if all(item["bom-ref"] != record["bom-ref"] for item in components):
                components.append(record)
    for path in sorted(system_objects):
        record = component(str(path), path)
        record["bom-ref"] = "system-link" + str(path)
        components.append(record)
    with link_map.open("rb") as f:
        map_hash = hashlib.file_digest(f, "sha256").hexdigest()
    root = component(binary_name, binary)
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "metadata": {"component": root, "properties": [
                prop("source:commit", commit), prop("cargo:target", triple), prop("cargo:profile", profile),
                prop("cargo:rustc", compiler.strip()), prop("cargo:lock-sha256", hashlib.sha256(lock_bytes).hexdigest()),
                prop("cargo:link-map-sha256", map_hash), prop("cargo:resolved-feature-tree", tree.rstrip()),
                prop("cargo:coverage", "Cargo build units, mapped archives and system objects in allocated ELF sections"),
            ]}, "components": components}


def verify_source(repo, commit):
    if output(["git", "rev-parse", "HEAD"], repo).strip() != commit or output(
        ["git", "status", "--porcelain", "--untracked-files=normal"], repo
    ):
        raise ValueError("requires an exact clean source checkout")


# Each binary retains the workspace lock and feature set of its installed build.
NATIVE_INPUTS = {
    "writ-approval-server": ("approval-server/Cargo.toml", "Cargo.lock", "writ-approval-server", []),
    "writ-serviced": ("service/Cargo.toml", "Cargo.lock", "writ-service", []),
    "writ-legacy-approval-lookup": ("persistence/sqlite/Cargo.toml", "Cargo.lock", "writ-ledger-sqlite",
                                    ["--features", "legacy-collision-review"]),
    "writ-manage-local": ("m9/management/Cargo.toml", "m9/management/Cargo.lock", "writ-local-management", []),
    "writ-policy-compile": ("m6/compiler/Cargo.toml", "m6/compiler/Cargo.lock", "writ-policy-compile", []),
}


def build(repo, triple, profile, commit, evidence_dir, binary_name="writ-serviced", *, compiler_workspace=False):
    repo = repo.resolve()
    compiler = output(["rustc", "-vV"], repo)
    if (triple not in TRIPLES or f"host: {triple}" not in compiler.splitlines()
            or "release: 1.99.1" not in compiler.splitlines()):
        raise ValueError("requires the pinned native Linux compiler")
    # The compiler distribution builder supplies its verified git archive after
    # moving both packages into one workspace to stabilize Cargo's path identities.
    if compiler_workspace and binary_name != "writ-policy-compile":
        raise ValueError("unexpected exported compilation workspace")
    if not compiler_workspace:
        verify_source(repo, commit)
    evidence_dir = evidence_dir.resolve()
    if evidence_dir.exists():
        raise ValueError("evidence directory already exists")
    manifest, lock, package, features = NATIVE_INPUTS[binary_name]
    lock_bytes = (repo / lock).read_bytes()
    args = ["--locked", "--target", triple, "--manifest-path", manifest, "-p", package, *features]
    tree = output(["cargo", "tree", *args, "-e", "normal,build,features", "--charset", "ascii",
                   "--format", "{p} [{f}]"], repo).replace(str(repo) + "/", "./")
    with TemporaryDirectory(prefix="writ-native-link-", dir=evidence_dir.parent) as tmp:
        link_map = Path(tmp) / "link.map"
        raw = output(["cargo", "rustc", *args, "--profile", profile, "--bin", binary_name,
                      "--message-format=json", "--", "-C", f"link-arg=-Wl,-Map={link_map}"], repo,
                     {**os.environ, "CARGO_TARGET_DIR": str(repo / "target")} if compiler_workspace else None)
        messages = [json.loads(line) for line in raw.splitlines()]
        if (repo / lock).read_bytes() != lock_bytes:
            raise ValueError("Cargo.lock changed during inventory")
        sysroot_lib = Path(output(["rustc", "--print", "target-libdir", "--target", triple], repo).strip()).resolve()
        result = inventory(repo, lock_bytes, messages, link_map, tree, triple, profile, commit, compiler, sysroot_lib,
                           binary_name=binary_name, manifest=manifest)
        raw_bytes = raw.encode("utf-8")
        result["metadata"]["properties"].append(prop("cargo:messages-sha256", hashlib.sha256(raw_bytes).hexdigest()))
        if not compiler_workspace:
            verify_source(repo, commit)
        (link_map.parent / "cargo-build.jsonl").write_bytes(raw_bytes)
        (link_map.parent / ("service.cdx.json" if binary_name == "writ-serviced" else binary_name + ".cdx.json")).write_text(
            json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
        link_map.parent.rename(evidence_dir)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--target", required=True, choices=TRIPLES)
    parser.add_argument("--profile", choices=["dev", "release"], default="release")
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    parser.add_argument("--binary", choices=("writ-serviced", "writ-approval-server", "writ-manage-local", "writ-legacy-approval-lookup"), default="writ-serviced")
    args = parser.parse_args()
    print(json.dumps(build(args.repo, args.target, args.profile, args.source_commit, args.evidence_dir, args.binary),
                     sort_keys=True, separators=(",", ":")))
