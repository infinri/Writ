"""Match the static SQLite and Rust library notices to the native service build inventory."""

import hashlib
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
    name, raw = sqlite_source(build, repo, commit, sqlite_archive)
    notices[name] = raw
    return notices, {"source_commit": commit, "target": triple, "rustc": compiler,
                     "mapped_sysroot": archives, "files": {k: sha256(v) for k, v in notices.items()}}


def distribution_notices(runtime):
    """Resolve the installed ELF inputs to their native Debian package notices."""
    notices = {}
    packages = {}
    files = {}
    for item in runtime["components"]:
        path = Path(item["bom-ref"])
        if not path.is_absolute() or ".." in path.parts or str(path) != item["name"]:
            raise ValueError("invalid installed runtime path")
        resolved = path.resolve(strict=True)
        digest = binary_digest(resolved)
        if item["hashes"] != [{"alg": "SHA-256", "content": digest}]:
            raise ValueError("installed runtime differs from its retained ELF input")
        # The package database can use either spelling across a merged-/usr upgrade.
        owners = set()
        spellings = [str(resolved), str(path)]
        if resolved.is_relative_to("/usr/lib") or resolved.is_relative_to("/usr/bin"):
            legacy = Path("/") / resolved.relative_to("/usr")
            if legacy.resolve() == resolved:
                spellings.append(str(legacy))
        for spelling in dict.fromkeys(spellings):
            query = subprocess.run(["dpkg-query", "-S", spelling], capture_output=True, text=True)
            if query.returncode not in (0, 1):
                raise ValueError("package ownership query failed")
            for line in query.stdout.splitlines():
                owner, sep, found = line.partition(": ")
                if sep and found == spelling and re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?", owner):
                    owners.add(owner)
        if len(owners) != 1:
            raise ValueError(f"no unique installed package for {path}")
        owner, = owners
        if owner not in packages:
            status = subprocess.check_output(
                ["dpkg-query", "-W", "-f=${Status}\\t${Version}\\t${Architecture}", owner], text=True)
            state, version, arch = status.split("\t")
            if state != "install ok installed" or not version or not arch:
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
                license_file = (root / ref).resolve(strict=True)
                if license_file.parent != root:
                    raise ValueError("unexpected common licence target")
                target = "platform/debian/common-licenses/" + ref
                notices[target] = _read_regular(license_file, BOM_LIMIT)
                common.add(target)
            packages[owner] = {"version": version, "architecture": arch,
                               "copyright": name, "common_licenses": sorted(common)}
        files[str(path)] = {"package": owner, "sha256": digest}
    return notices, {"packages": packages, "elf_inputs": files}
