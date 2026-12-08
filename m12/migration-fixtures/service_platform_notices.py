"""Match the static SQLite and Rust library notices to the native service build inventory."""

import hashlib
import os
from io import BytesIO
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from release_evidence import sha256
from runtime_bom import BOM_LIMIT, _read_regular
from service_distribution_bom import binary_digest


def property_value(record, name):
    values = [prop["value"] for prop in record["properties"] if prop["name"] == name]
    if len(values) != 1:
        raise ValueError(f"expected one {name} in the build inventory")
    return values[0]


def sqlite_source(build, repo, commit, archive):
    sqlite, = [part for part in build["components"] if part["bom-ref"] == "native/sqlite"]
    # The installer's authenticated input pins belong to the source revision
    # whose linker evidence identified the retained sqlite3.o.
    installer = subprocess.check_output(["git", "-C", str(repo), "show", f"{commit}:m1/tools/install-sqlite.sh"]).decode()
    def pin(field, pattern):
        values = re.findall(rf"^{field}=({pattern})[ \t]*(?:#.*)?$", installer, re.MULTILINE)
        if len(values) != 1:
            raise ValueError(f"missing exact SQLite installer pin {field}")
        return values[0]

    if sqlite["version"] != pin("SQLITE_VERSION", r"[0-9.]+"):
        raise ValueError("retained SQLite version differs from the installer")
    stem = "sqlite-amalgamation-" + pin("SQLITE_NUM", r"[0-9]+")
    raw = _read_regular(archive, 64 * 1024 * 1024)
    if hashlib.sha3_256(raw).hexdigest() != pin("SQLITE_ZIP_SHA3", "[0-9a-f]{64}"):
        raise ValueError("SQLite source archive differs from the installer pin")
    with ZipFile(BytesIO(raw)) as zipped:
        source = zipped.read(stem + "/sqlite3.c")
        header = zipped.read(stem + "/sqlite3.h")
    if hashlib.sha3_256(source).hexdigest() != pin("SQLITE_C_SHA3", "[0-9a-f]{64}"):
        raise ValueError("SQLite amalgamation differs from the installer pin")
    source_id = property_value(sqlite, "writ:sqlite:source-id")
    if re.findall(rb'^#define SQLITE_SOURCE_ID\s+"([^"\r\n]+)"', header, re.MULTILINE) != [source_id.encode("ascii")]:
        raise ValueError("source header differs from the linked SQLite source ID")
    return "platform/sqlite/" + stem + ".zip", raw


def system_link_inputs(build):
    files = []
    for item in build["components"]:
        ref = item["bom-ref"]
        if ref.startswith("system-link/"):
            name = item["name"]
            if ref != "system-link" + name or not Path(name).is_absolute():
                raise ValueError("invalid system linker input identity")
            files.append({**item, "bom-ref": name})
    return {"components": files}


def platform_notices(build, repo, commit, sqlite_archive, toolchain):
    metadata = build["metadata"]
    triple = property_value(metadata, "writ:cargo:target")
    if triple not in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"):
        raise ValueError("unsupported native target")
    compiler = subprocess.check_output([str(toolchain / "bin" / "rustc"), "-vV"], text=True).strip()
    if compiler != property_value(metadata, "writ:cargo:rustc") or f"host: {triple}" not in compiler.splitlines():
        raise ValueError("Rust toolchain differs from build evidence")
    std = toolchain / "lib" / "rustlib" / triple / "lib"
    archives = {}
    for component in build["components"]:
        ref = component["bom-ref"]
        if not ref.startswith("rust-sysroot/"):
            continue
        filename = ref.removeprefix("rust-sysroot/")
        if not re.fullmatch(r"lib[A-Za-z0-9_]+-[0-9a-f]+\.rlib", filename) or ref in archives:
            raise ValueError("invalid or duplicate mapped Rust sysroot archive")
        digest = binary_digest(std / filename)
        if component["hashes"] != [{"alg": "SHA-256", "content": digest}]:
            raise ValueError("Rust sysroot archive differs from the linked input")
        archives[ref] = digest
    if not archives:
        raise ValueError("no linked Rust sysroot archives")
    root = toolchain / "share" / "doc" / "rust"
    files = [root / "COPYRIGHT-library.html", *sorted((root / "licenses").glob("*.txt"))]
    if len(files) < 2:
        raise ValueError("toolchain licence directory is empty")
    notices = {}
    for path in files:
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+", path.name):
            raise ValueError("invalid toolchain licence name")
        notices["platform/rust/" + path.relative_to(root).as_posix()] = _read_regular(path, BOM_LIMIT)
    materials, link = distribution_notices(system_link_inputs(build))
    notices.update(materials)
    name, raw = sqlite_source(build, repo, commit, sqlite_archive)
    notices[name] = raw
    return notices, {"source_commit": commit, "target": triple, "rustc": compiler,
                     "mapped_sysroot": archives, "system_link": link, "files": {k: sha256(v) for k, v in notices.items()}}


def package_owners(paths, *, batch=True):
    """Find each exact installed path's unique Debian owner, including merged-/usr spellings."""
    by_spelling = {}
    found = {str(p): set() for p in paths}
    package_name = r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?"
    diverted = set()
    exact_claims = {}
    env = {**os.environ, "LC_ALL": "C"}
    for name in found:
        path = Path(name)
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("invalid installed runtime path")
        resolved = path.resolve(strict=True)
        spellings = {name, str(resolved)}
        if resolved.is_relative_to("/usr/lib") or resolved.is_relative_to("/usr/bin"):
            legacy = Path("/") / resolved.relative_to("/usr")
            if legacy.resolve() == resolved:
                spellings.add(str(legacy))
        for spelling in spellings:
            by_spelling.setdefault(spelling, []).append(name)
    spellings = sorted(by_spelling)
    # Service and service-linked operator ELF inventories retain their original
    # per-spelling lookup. The complete stdlib uses bulk dpkg queries.
    group_size = 128 if batch else 1
    for offset in range(0, len(spellings), group_size):
        query = subprocess.run(["dpkg-query", "-S", *spellings[offset:offset + group_size]],
                               capture_output=True, text=True, env=env)
        if query.returncode not in (0, 1):
            raise ValueError("package ownership query failed")
        for line in query.stdout.splitlines():
            owner, sep, spelling = line.partition(": ")
            if sep and spelling in by_spelling:
                if re.fullmatch(rf"(?:local diversion|diversion by {package_name}) (?:from|to)", owner):
                    diverted.add(spelling)
                    continue
                if not re.fullmatch(package_name, owner):
                    if batch:
                        raise ValueError("ambiguous installed package owner: " + spelling)
                    # A diversion or shared spelling cannot attest ownership.
                    # An independent, exact canonical/merged spelling must.
                    continue
                exact_claims.setdefault(spelling, set()).add(owner)
                for name in by_spelling[spelling]:
                    found[name].add(owner)
    for name, matches in found.items():
        if len(matches) != 1:
            raise ValueError("no unique installed package for " + name)
    # A diversion declaration describes redirection; it is not a file owner.
    # For regular files affected by one, require an independently claimed,
    # undiverted spelling and the installed package's own file content record.
    # Debian's md5sums list identifies package inputs here. SHA-256 remains
    # the delivery digest for the actual file.
    checksums = {}
    affected = {name for spelling in diverted for name in by_spelling[spelling]}
    for name in affected:
        owner, = found[name]
        if owner not in checksums:
            listing = subprocess.check_output(["dpkg-query", "--control-show", owner, "md5sums"],
                                              text=True, env=env)
            records = {}
            for digest, path in re.findall(r"^([0-9a-f]{32})  (.+)$", listing, re.MULTILINE):
                if path in records:
                    raise ValueError("duplicate installed package file record for " + path)
                records[path] = digest
            checksums[owner] = records
        expected = {checksums[owner][spelling[1:]] for spelling in exact_claims.keys() - diverted
                    if name in by_spelling[spelling] and exact_claims[spelling] == {owner}
                    and spelling[1:] in checksums[owner]}
        with Path(name).resolve(strict=True).open("rb") as installed:
            actual = hashlib.file_digest(installed, lambda: hashlib.md5(usedforsecurity=False)).hexdigest()
        if expected != {actual}:
            raise ValueError("no matching undiverted package file record for " + name)
    return {name: next(iter(matches)) for name, matches in found.items()}


def distribution_notices(runtime, *, batch=False):
    """Resolve the installed ELF inputs to their native Debian package notices."""
    notices = {}
    packages = {}
    files = {}
    ownership = package_owners((item["bom-ref"] for item in runtime["components"]), batch=batch)
    for item in runtime["components"]:
        path = Path(item["bom-ref"])
        if not path.is_absolute() or ".." in path.parts or str(path) != item["name"]:
            raise ValueError("invalid installed runtime path")
        resolved = path.resolve(strict=True)
        digest = binary_digest(resolved)
        if item["hashes"] != [{"alg": "SHA-256", "content": digest}]:
            raise ValueError("installed runtime differs from its retained ELF input")
        owner = ownership[str(path)]
        if owner not in packages:
            status = subprocess.check_output(
                ["dpkg-query", "-W", "-f=${Status}\\t${Version}\\t${Architecture}\\t${source:Package}\\t${source:Version}", owner], text=True)
            state, version, arch, source_package, source_version = status.split("\t")
            if state != "install ok installed" or not all((version, arch, source_package, source_version)):
                raise ValueError(f"incomplete package status for {owner}")
            doc = Path("/usr/share/doc") / owner.split(":")[0] / "copyright"
            actual = doc.resolve(strict=True)
            if not actual.is_relative_to("/usr/share/doc") or actual.name != "copyright":
                raise ValueError(f"invalid copyright path for {owner}")
            name = "platform/debian/" + owner.replace(":", "/") + "/copyright"
            content = _read_regular(actual, BOM_LIMIT)
            notices[name] = content
            common = set()
            for ref in re.findall(rb"/usr/share/common-licenses/([A-Za-z0-9+_.-]+)", content):
                ref = ref.decode("ascii").rstrip(".")
                root = Path("/usr/share/common-licenses")
                # The GnuPG Debian copyright uses the version spelling GPL-2.0.
                # Debian ships the full version-2 text as common-licenses/GPL-2.
                filename = "GPL-2" if ref == "GPL-2.0" and not (root / ref).exists() else ref
                license_file = (root / filename).resolve(strict=True)
                if license_file.parent != root:
                    raise ValueError("unexpected common licence target")
                target = "platform/debian/common-licenses/" + ref
                notices[target] = _read_regular(license_file, BOM_LIMIT)
                common.add(target)
            packages[owner] = {"version": version, "architecture": arch,
                               "source_package": source_package, "source_version": source_version,
                               "copyright": name, "common_licenses": sorted(common)}
        files[str(path)] = {"package": owner, "sha256": digest}
    return notices, {"packages": packages, "elf_inputs": files}
