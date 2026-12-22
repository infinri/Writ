"""Inventory the installed Linux service and its resolved ELF load-time files."""

from hashlib import file_digest
import os
from pathlib import Path
import re
import runpy
import subprocess


INTERPRETERS = {
    "x86_64": "/lib64/ld-linux-x86-64.so.2",
    "aarch64": "/lib/ld-linux-aarch64.so.1",
}


def component(name, path):
    with path.open("rb") as source:
        checksum = file_digest(source, "sha256").hexdigest()
    return {"type": "file", "bom-ref": name, "name": name,
            "hashes": [{"alg": "SHA-256", "content": checksum}]}


def trace_diagnostic(line):
    # Retain delimiters and whitespace for diagnosis. The job publishes the
    # last exception line as an Actions annotation, so encode controls and %.
    bounded = line[:256]
    bounded = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", bounded)
    bounded = re.sub(r"/(?:home|tmp)/[^\s()]+", "<local-path>", bounded)
    rendered = ascii(bounded).replace("%", r"\x25")
    return rendered + ("..." if len(line) > 256 else "")


def traced_files(lines, architecture, installed, evidence):
    """Bind the loader's file rows to independent kernel mappings of that child."""
    vdso = evidence["vdso"]
    vdso_seen = False
    files = {}
    addresses = set()
    mapped = {str(installed)}
    loader = INTERPRETERS[architecture]
    for number, line in enumerate(lines, start=1):
        entry = re.fullmatch(r"\s*(?:(\S+) => )?(?:(\S+) )?\((0x[0-9a-fA-F]{1,16})\)", line)
        if entry is None:
            raise ValueError(f"unresolved {architecture} service runtime dependency, "
                             f"loader line {number}: {trace_diagnostic(line)}")
        soname, path, address = entry.groups()
        address = int(address, 16)
        if not address or address in addresses:
            raise ValueError(f"invalid or duplicate mapping address on loader line {number}")
        addresses.add(address)
        if soname is None and path in (None, "linux-vdso.so.1"):
            if path is None and address == evidence["binary_base"]:
                continue
            if address != vdso or vdso_seen:
                raise ValueError(f"vDSO mapping differs from loader AT_SYSINFO_EHDR on line {number}")
            vdso_seen = True
        elif (path is None or not Path(path).is_absolute() or path in files
              or (soname is not None and soname in files.values())
              or soname == "linux-vdso.so.1" or address == vdso):
            raise ValueError(f"unexpected {architecture} dynamic loader inventory, "
                             f"loader line {number}: {trace_diagnostic(line)}")
        else:
            canonical = str(Path(path).resolve())
            if canonical in mapped or address not in evidence["bases"].get(canonical, set()):
                raise ValueError("loader row differs from its kernel file mapping")
            mapped.add(canonical)
            files[path] = soname
    if not vdso_seen:
        raise ValueError("missing vDSO mapping for loader AT_SYSINFO_EHDR")
    if loader not in files:
        raise ValueError("dynamic loader missing from its file inventory")
    # The default loader may still have the distribution cache mapped as
    # read-only data while emitting its list. Keep its real resolution policy.
    cache = "/etc/ld.so.cache"
    if cache in evidence["readonly_files"]:
        mapped.add(cache)
    if mapped != evidence["mapped"]:
        raise ValueError("kernel file mappings differ from loader inventory")
    return files


def dependency_graph(dynamic, installed, files, loader, binary_name="writ-serviced"):
    """Resolve each file's declared ELF edges to this loader's exact file set."""
    refs = {str(installed): binary_name, **{path: path for path in files}}
    aliases = {path: path for path in files}
    needed = {}
    current = None
    for name, soname in files.items():
        if soname is not None:
            aliases[soname] = name
    for line in dynamic.splitlines():
        if line.startswith("File: "):
            current = line.removeprefix("File: ")
            if current not in refs or current in needed:
                raise ValueError("unexpected or duplicate ELF dynamic table")
            needed[current] = set()
        elif "(NEEDED)" in line or "(SONAME)" in line:
            row = re.search(r"\((NEEDED|SONAME)\)\s+(?:Shared library|Library soname): \[([^\]]+)\]$", line)
            if current is None or row is None:
                raise ValueError("unbound or invalid ELF DT_NEEDED or SONAME")
            kind, value = row.groups()
            if kind == "NEEDED":
                needed[current].add(value)
            elif current in files:
                if aliases.setdefault(value, current) != current:
                    raise ValueError("ambiguous ELF library soname")
    if needed.keys() != refs.keys():
        raise ValueError("missing ELF dynamic table")
    needed[str(installed)].add(loader)
    try:
        return [{"ref": refs[path], "dependsOn": sorted({aliases[name] for name in needed[path]})}
                for path in sorted(needed, key=refs.get)]
    except KeyError as error:
        raise ValueError("resolved service files do not cover ELF DT_NEEDED dependencies") from error


def runtime_inventory(installed, architecture, commit, expected_sha256, *, binary_name="writ-serviced"):
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("expected an exact source commit")
    env = {"PATH": os.defpath, "LC_ALL": "C"}
    headers = subprocess.check_output(["readelf", "-Wl", installed], text=True, env=env)
    loader = INTERPRETERS[architecture]
    if re.findall(r"\[Requesting program interpreter: ([^\]]+)\]", headers) != [loader]:
        raise ValueError("unexpected native service interpreter")
    installed = installed.resolve(strict=True)
    snapshot = runpy.run_path(str(Path(__file__).resolve().parents[2] / "m5/model-contracts/curl-runtime.py"))
    listing, evidence = snapshot["loader_snapshot"]([loader, "--list", installed], installed, env)
    files = traced_files(listing.splitlines(), architecture, installed, evidence)
    # Verify that the traced file set accounts for each ELF DT_NEEDED name,
    # including transitive dependencies and the interpreter's SONAME.
    dynamic = subprocess.check_output(["readelf", "-Wd", installed, *files], text=True, env=env)
    dependencies = dependency_graph(dynamic, installed, files, loader, binary_name)
    service = component(binary_name, installed)
    if service["hashes"][0]["content"] != expected_sha256:
        raise ValueError("installed service changed during runtime inventory")
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
        "metadata": {"component": service, "properties": [
            {"name": "writ:source:commit", "value": commit},
            {"name": "writ:target:architecture", "value": architecture},
            {"name": "writ:runtime:coverage", "value": ("installed-service-and-resolved-elf-files" if binary_name == "writ-serviced"
                                                        else "installed-operator-and-resolved-elf-files")},
        ]},
        "components": [component(path, Path(path)) for path in sorted(files)],
        "dependencies": dependencies,
    }
