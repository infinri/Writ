"""Package verified Cargo sources and notices for the crates in a native service build."""

import argparse
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tomllib
from tempfile import NamedTemporaryFile

from installed_release import _directory_sync
from migration_plan import unique_fields
from release_evidence import sha256
from release_review import _archive_entry, _pin
from service_cargo_bom import VENDORED_PATH
from check_deps import vendored_files_sha256
from runtime_bom import BOM_LIMIT, _read_regular

REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
NOTICE = re.compile(r"^(?:licen[sc]es?|copying|copyright|notice)(?:[._-].*)?$", re.I)
ARCHIVE_LIMIT = 64 * 1024 * 1024


def reviewed_inputs(raw, expected):
    if sha256(raw) != _pin(expected):
        raise ValueError("inventory differs from its reviewed digest")
    return json.loads(raw, object_pairs_hook=unique_fields)


def packages(build, dependencies):
    reviewed = {p["purl"]: p for p in dependencies["components"]}
    if len(reviewed) != len(dependencies["components"]):
        raise ValueError("duplicate package in dependency review")
    selected = {}
    for component in build["components"]:
        props = component.get("properties", [])
        sources = [p["value"] for p in props if p["name"] == "writ:cargo:source"]
        checksums = [p["value"] for p in props if p["name"] == "writ:cargo:crate-sha256"]
        if not sources and not checksums and not component["bom-ref"].startswith("registry+"):
            continue
        name, version = component["name"], component["version"]
        if (sources != [REGISTRY] or len(checksums) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]+", name)
                or not re.fullmatch(r"[0-9][A-Za-z0-9.+-]*", version)
                or component["bom-ref"] != f"{REGISTRY}#{name}@{version}"):
            raise ValueError("unsupported native build package identity")
        purl = f"pkg:cargo/{name}@{version}"
        record = reviewed.get(purl)
        if (not record or record["name"] != name or record["version"] != version
                or record["hashes"] != [{"alg": "SHA-256", "content": _pin(checksums[0])}]
                or not any(p["name"] == "writ:allow-list" for p in record["properties"])
                or len(record["licenses"]) != 1 or not record["licenses"][0].get("expression")):
            raise ValueError(f"missing matching licence and checksum review for {purl}")
        stem = f"{name}-{version}"
        if stem in selected:
            raise ValueError("ambiguous build package")
        selected[stem] = (checksums[0], record)
    if not selected:
        raise ValueError("empty registry build inventory")
    return selected


def add(output, name, data):
    output.addfile(_archive_entry(name, len(data)), BytesIO(data))


def vendored_notice(output, repo, commit, lock, build, review):
    local = [p for p in tomllib.loads(lock.decode())["package"] if p["name"] == "serde_with" and "source" not in p]
    items = [c for c in build["components"] if c["name"] == "serde_with"]
    if not local:
        if any(c["bom-ref"].startswith(VENDORED_PATH) for c in items):
            raise ValueError("vendored build unit absent from the selected lock")
        return []
    version = local[0]["version"]
    if (len(local) != 1 or len(items) != 1
            or items[0]["bom-ref"] != f"{VENDORED_PATH}#serde_with@{version}"):
        raise ValueError("missing or ambiguous vendored service build unit")
    purl = "pkg:generic/writ/serde_with@" + version.replace("+", "%2B")
    records = [r for r in review["components"] if r["purl"] == purl]
    if len(records) != 1:
        raise ValueError("missing vendored dependency review")
    record, = records
    props = {p["name"]: p["value"] for p in items[0]["properties"]}
    tree_pin = _pin(props["writ:cargo:tree-sha256"])
    if (record["name"] != "serde_with" or record["version"] != version
            or record["hashes"] != [{"alg": "SHA-256", "content": tree_pin}]
            or props["writ:vendored:path"] != VENDORED_PATH
            or not any(p["name"] == "writ:allow-list" for p in record["properties"])
            or any({"name": key, "value": props[key]} not in record["properties"] for key in
                   ("writ:vendored:path", "writ:vendored:upstream_checksum", "writ:vendored:upstream_version"))):
        raise ValueError("vendored build unit differs from dependency review")
    raw = subprocess.check_output(["git", "-c", "tar.umask=0022", "archive", "--format=tar", commit,
                                   "--", VENDORED_PATH], cwd=repo)
    files, notices = {}, {}
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
        for member in archive:
            if member.isdir():
                continue
            rel = PurePosixPath(member.name).relative_to(VENDORED_PATH)
            if not member.isfile() or ".." in rel.parts or rel.as_posix() in files:
                raise ValueError("invalid vendored release source member")
            with archive.extractfile(member) as stream:
                data = stream.read()
            mode = "100755" if member.mode & 0o100 else "100644"
            files[rel.as_posix()] = (mode, hashlib.sha256(data).digest())
            if NOTICE.fullmatch(rel.name):
                notices[member.name] = data
        with archive.extractfile(VENDORED_PATH + "/Cargo.toml") as manifest:
            package = tomllib.load(manifest)["package"]
    if (vendored_files_sha256((name, *entry) for name, entry in files.items()) != tree_pin
            or (package["name"], package["version"]) != ("serde_with", version)
            or record["licenses"] != [{"expression": package["license"]}]
            or not {VENDORED_PATH + "/LICENSE-MIT", VENDORED_PATH + "/LICENSE-APACHE"} <= notices.keys()):
        raise ValueError("vendored archive differs from its reviewed source or licences")
    path = "sources/serde_with-" + version + ".tar"
    add(output, path, raw)
    for name, data in sorted(notices.items()):
        add(output, "notices/" + name, data)
    return [{"package": purl, "source_path": path, "source_sha256": sha256(raw), "tree_sha256": tree_pin,
             "licenses": record["licenses"], "review": record["properties"], "archive_notices": sorted(notices)}]


def bundle(repo, commit, build_raw, build_pin, review_raw, review_pin, crate_dirs, destination,
           *, sqlite_archive=None, rust_sysroot=None, installed_raw=None, installed_pin=None):
    build = reviewed_inputs(build_raw, build_pin)
    review = reviewed_inputs(review_raw, review_pin)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("expected an exact source commit")
    source = [p["value"] for p in build["metadata"]["properties"] if p["name"] == "writ:source:commit"]
    if source != [commit] or build["metadata"]["component"]["name"] != "writ-serviced":
        raise ValueError("unbound native service build inventory")
    git = ["git", "-C", str(repo)]
    lock = subprocess.check_output([*git, "show", f"{commit}:Cargo.lock"])
    lock_pins = [p["value"] for p in build["metadata"]["properties"] if p["name"] == "writ:cargo:lock-sha256"]
    if lock_pins != [sha256(lock)]:
        raise ValueError("native build does not bind the selected source lock")
    selected = packages(build, review)
    paths = subprocess.check_output([*git, "ls-tree", "-rz", "--name-only", commit, "--", "LICENSE",
                                     "THIRD-PARTY-NOTICES.md", "third-party-licenses"]).decode().split("\0")[:-1]
    if not {"LICENSE", "THIRD-PARTY-NOTICES.md"}.issubset(paths):
        raise ValueError("source lacks the project's release notices")
    with NamedTemporaryFile(dir=destination.parent) as staged:
        with tarfile.open(fileobj=staged, mode="w|", format=tarfile.PAX_FORMAT) as output:
            for path in sorted(paths):
                add(output, path, subprocess.check_output([*git, "show", f"{commit}:{path}"]))
            if ((sqlite_archive is None) != (rust_sysroot is None) or (installed_raw is None) != (installed_pin is None)
                    or (installed_raw is not None and sqlite_archive is None)):
                raise ValueError("supply both native platform inputs")
            if sqlite_archive is not None:
                from service_platform_notices import platform_notices
                materials, platform = platform_notices(build, repo, commit, sqlite_archive, rust_sysroot)
                if installed_raw is not None:
                    from service_distribution_bom import distribute
                    from service_platform_notices import distribution_notices
                    runtime = reviewed_inputs(installed_raw, installed_pin)
                    distribute(build_raw, installed_raw, binary_sha256=build["metadata"]["component"]["hashes"][0]["content"],
                               source_commit=commit, target=platform["target"], build_sha256=build_pin, runtime_sha256=installed_pin)
                    system_files, distribution = distribution_notices(runtime)
                    materials.update(system_files)
                    platform["distribution"] = distribution
                    platform["installed_bom_sha256"] = installed_pin
                    platform["files"].update({name: sha256(data) for name, data in system_files.items()})
                platform["build_bom_sha256"] = build_pin
                for name, data in sorted(materials.items()):
                    add(output, name, data)
                add(output, "platform/index.json", (json.dumps(platform, indent=2, sort_keys=True) + "\n").encode())
            records = vendored_notice(output, repo, commit, lock, build, review)
            for stem, (checksum, record) in sorted(selected.items()):
                name = f"{stem}.crate"
                source_path = next((directory / name for directory in crate_dirs if (directory / name).is_file()), None)
                if source_path is None:
                    raise ValueError(f"missing registry source {name}")
                raw = _read_regular(source_path, ARCHIVE_LIMIT)
                if sha256(raw) != checksum:
                    raise ValueError(f"registry archive differs from the build: {name}")
                # Carry the exact source, including notices in source-file headers.
                add(output, "sources/" + name, raw)
                notices = []
                with tarfile.open(fileobj=BytesIO(raw), mode="r:gz") as crate:
                    for member in crate:
                        path = PurePosixPath(member.name)
                        if not member.isfile() or not NOTICE.fullmatch(path.name):
                            continue
                        if (path.parts[0] != stem or ".." in path.parts or str(path) != member.name
                                or member.name in notices or member.size > BOM_LIMIT):
                            raise ValueError(f"unexpected notice member in {name}")
                        with crate.extractfile(member) as text:
                            add(output, "notices/" + member.name, text.read())
                        notices.append(member.name)
                records.append({"package": record["purl"], "source_sha256": checksum,
                                "licenses": record["licenses"], "review": record["properties"],
                                "archive_notices": sorted(notices)})
            index = {"source_commit": commit, "build_bom_sha256": build_pin, "dependency_bom_sha256": review_pin,
                     "packages": records}
            add(output, "index.json", (json.dumps(index, sort_keys=True, indent=2) + "\n").encode())
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, destination)
        _directory_sync(destination.parent)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--build-bom", required=True, type=Path)
    parser.add_argument("--build-sha256", required=True)
    parser.add_argument("--dependency-bom", required=True, type=Path)
    parser.add_argument("--dependency-sha256", required=True)
    parser.add_argument("--crate-dir", action="append", required=True, type=Path)
    parser.add_argument("--sqlite-source", type=Path, help="amalgamation archive used by the native build")
    parser.add_argument("--rust-sysroot", type=Path, help="native build toolchain with installed library notices")
    parser.add_argument("--installed-bom", type=Path)
    parser.add_argument("--installed-sha256")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        bundle(args.repo, args.source_commit, _read_regular(args.build_bom, BOM_LIMIT), args.build_sha256,
               _read_regular(args.dependency_bom, BOM_LIMIT), args.dependency_sha256, args.crate_dir, args.output,
               sqlite_archive=args.sqlite_source, rust_sysroot=args.rust_sysroot,
               installed_raw=_read_regular(args.installed_bom, BOM_LIMIT) if args.installed_bom else None,
               installed_pin=args.installed_sha256)
    except (KeyError, OSError, TypeError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Cannot package native service Cargo notices: {exc}\n")
