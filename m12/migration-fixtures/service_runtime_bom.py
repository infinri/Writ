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


def runtime_inventory(installed, architecture, commit, expected_sha256):
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("expected an exact source commit")
    env = {"PATH": os.defpath, "LC_ALL": "C"}
    headers = subprocess.check_output(["readelf", "-Wl", installed], text=True, env=env)
    loader = INTERPRETERS[architecture]
    if re.findall(r"\[Requesting program interpreter: ([^\]]+)\]", headers) != [loader]:
        raise ValueError("unexpected native service interpreter")
    lines = subprocess.check_output([loader, "--list", installed], text=True, env=env).splitlines()
    files = {}
    for number, line in enumerate(lines, start=1):
        entry = re.fullmatch(r"\s*(?:(\S+) => )?(\S+) \(0x[0-9a-f]+\)", line)
        if entry is None:
            raise ValueError(f"unresolved {architecture} service runtime dependency, "
                             f"loader line {number}: {trace_diagnostic(line)}")
        soname, path = entry.groups()
        if soname is None and path == "linux-vdso.so.1":
            continue
        if not Path(path).is_absolute() or path in files:
            raise ValueError(f"unexpected {architecture} dynamic loader inventory, "
                             f"loader line {number}: {trace_diagnostic(line)}")
        files[path] = component(path, Path(path))
    if loader not in files:
        raise ValueError("dynamic loader missing from its file inventory")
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
        "components": [files[path] for path in sorted(files)],
    }
