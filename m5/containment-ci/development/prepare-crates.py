#!/usr/bin/env python3
"""Download or vendor the exact crates.io packages in Cargo.lock."""

import argparse
import hashlib
import json
import pathlib
import re
import shutil
import tarfile
import tomllib
import urllib.request


def locked_crates(lockfile):
    with lockfile.open("rb") as stream:
        packages = tomllib.load(stream)["package"]
    for package in packages:
        source = package.get("source")
        if source is None:
            continue
        name, version, checksum = (package[key] for key in ("name", "version", "checksum"))
        if (
            source != "registry+https://github.com/rust-lang/crates.io-index"
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", name)
            or not re.fullmatch(r"[0-9][a-zA-Z0-9.+-]*", version)
            or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        ):
            raise SystemExit(f"unsupported Cargo.lock package: {name} {version}")
        yield name, version, checksum


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def combined_crates(lockfiles):
    """Merge canonical archive identities before downloading or extracting."""
    archives = {}
    for lockfile in lockfiles:
        for name, version, checksum in locked_crates(lockfile):
            if archives.setdefault((name, version), checksum) != checksum:
                raise SystemExit(f"conflicting Cargo.lock checksums: {name} {version}")
    return [(name, version, checksum) for (name, version), checksum in archives.items()]


def vendor(archive, root, package_dir, checksum):
    with tarfile.open(archive, "r:gz") as stream:
        members = stream.getmembers()
        for entry in members:
            path = pathlib.PurePosixPath(entry.name)
            if (
                path.is_absolute()
                or not path.parts
                or path.parts[0] != package_dir
                or ".." in path.parts
                or not (entry.isdir() or entry.isfile())
                or path == pathlib.PurePosixPath(package_dir, ".cargo-checksum.json")
            ):
                raise SystemExit(f"invalid entry in {archive.name}: {entry.name}")
        stream.extractall(root, members, filter="data")
    directory = root / package_dir
    files = {
        file.relative_to(directory).as_posix(): digest(file)
        for file in sorted(directory.rglob("*"))
        if file.is_file()
    }
    if "Cargo.toml" not in files:
        raise SystemExit(f"missing Cargo.toml in {archive.name}")
    (directory / ".cargo-checksum.json").write_text(
        json.dumps({"files": files, "package": checksum}, sort_keys=True),
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("download", "vendor"))
    parser.add_argument("lockfile", type=pathlib.Path)
    parser.add_argument("archives", type=pathlib.Path)
    parser.add_argument("--include-lock", type=pathlib.Path, action="append", default=[],
                        help="include an additional reviewed lockfile in the same archive inventory")
    parser.add_argument("--vendor-dir", type=pathlib.Path)
    parser.add_argument("--base-lock", type=pathlib.Path,
                        help="download only registry inputs absent from a verified base lock")
    parser.add_argument("--supplement", type=pathlib.Path,
                        help="look here for archives missing from the primary directory")
    args = parser.parse_args()
    packages = combined_crates([args.lockfile, *args.include_lock])
    if args.mode == "download":
        if args.supplement is not None:
            parser.error("--supplement is only supported in vendor mode")
        if args.base_lock is not None:
            combined_crates([args.base_lock, args.lockfile, *args.include_lock])
            baseline = set(combined_crates([args.base_lock]))
            packages = [package for package in packages if package not in baseline]
        args.archives.mkdir()
    else:
        if args.base_lock is not None:
            parser.error("--base-lock is only supported in download mode")
        if args.vendor_dir is None:
            parser.error("vendor mode requires --vendor-dir")
        args.vendor_dir.mkdir()
    for name, version, checksum in packages:
        package_dir = f"{name}-{version}"
        archive = args.archives / f"{package_dir}.crate"
        if args.mode == "download":
            url = f"https://static.crates.io/crates/{name}/{archive.name}"
            with urllib.request.urlopen(url, timeout=60) as source, archive.open("xb") as out:
                shutil.copyfileobj(source, out)
        elif args.supplement is not None and not archive.exists():
            archive = args.supplement / archive.name
        if digest(archive) != checksum:
            raise SystemExit(f"Cargo.lock checksum mismatch: {archive.name}")
        if args.mode == "vendor":
            vendor(archive, args.vendor_dir, package_dir, checksum)
    print(f"Verified {len(packages)} Cargo.lock registry archives")


if __name__ == "__main__":
    main()
