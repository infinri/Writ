"""Inventory the installed Linux service and its resolved ELF load-time files."""

from hashlib import file_digest
import os
from pathlib import Path
import re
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


def traced_files(lines, architecture):
    """Separate GNU ld.so's auxiliary vector from the same process's load rows."""
    vdso = None
    vdso_seen = False
    listing = False
    files = {}
    addresses = set()
    loader = INTERPRETERS[architecture]
    for number, line in enumerate(lines, start=1):
        if not listing and re.fullmatch(r"AT_(?:[A-Z_0-9]+|\?\?\? \(0x[0-9a-f]+\)):.*", line):
            if line.startswith("AT_SYSINFO_EHDR:"):
                entry = re.fullmatch(r"AT_SYSINFO_EHDR:\s*(0x[0-9a-fA-F]{1,16})\s*", line)
                if vdso is not None or entry is None or not int(entry[1], 16):
                    raise ValueError("missing, invalid or duplicate loader AT_SYSINFO_EHDR")
                vdso = int(entry[1], 16)
            continue
        listing = True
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
            if vdso is None:
                raise ValueError("vDSO row lacks loader AT_SYSINFO_EHDR")
            if address != vdso or vdso_seen:
                raise ValueError(f"vDSO mapping differs from loader AT_SYSINFO_EHDR on line {number}")
            vdso_seen = True
        elif (path is None or not Path(path).is_absolute() or path in files
              or (soname is not None and soname in files.values())
              or soname == "linux-vdso.so.1" or address == vdso):
            raise ValueError(f"unexpected {architecture} dynamic loader inventory, "
                             f"loader line {number}: {trace_diagnostic(line)}")
        else:
            files[path] = soname
    if not vdso_seen:
        raise ValueError("missing vDSO mapping for loader AT_SYSINFO_EHDR")
    if loader not in files:
        raise ValueError("dynamic loader missing from its file inventory")
    return files


def runtime_inventory(installed, architecture, commit, expected_sha256):
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("expected an exact source commit")
    env = {"PATH": os.defpath, "LC_ALL": "C"}
    headers = subprocess.check_output(["readelf", "-Wl", installed], text=True, env=env)
    loader = INTERPRETERS[architecture]
    if re.findall(r"\[Requesting program interpreter: ([^\]]+)\]", headers) != [loader]:
        raise ValueError("unexpected native service interpreter")
    lines = subprocess.check_output([loader, "--list", installed], text=True,
                                    env={**env, "LD_SHOW_AUXV": "1"}).splitlines()
    files = traced_files(lines, architecture)
    # Verify that the traced file set accounts for each ELF DT_NEEDED name,
    # including transitive dependencies and the interpreter's SONAME.
    dynamic = subprocess.check_output(["readelf", "-Wd", installed, *files], text=True, env=env)
    needed = re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dynamic)
    sonames = re.findall(r"\(SONAME\)\s+Library soname: \[([^\]]+)\]", dynamic)
    resolved = set(files) | set(files.values()) | set(sonames)
    if len(needed) != dynamic.count("(NEEDED)") or not set(needed) <= resolved:
        raise ValueError("resolved service files do not cover ELF DT_NEEDED dependencies")
    service = component("writ-serviced", installed)
    if service["hashes"][0]["content"] != expected_sha256:
        raise ValueError("installed service changed during runtime inventory")
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
        "metadata": {"component": service, "properties": [
            {"name": "writ:source:commit", "value": commit},
            {"name": "writ:target:architecture", "value": architecture},
            {"name": "writ:runtime:coverage", "value": "installed-service-and-resolved-elf-files"},
        ]},
        "components": [component(path, Path(path)) for path in sorted(files)],
    }
