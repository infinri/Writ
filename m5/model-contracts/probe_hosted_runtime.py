"""Inspect the CI distribution loader and exercise a synthetic loopback TLS deployment."""

import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from test_curl_runtime import CURL, HERE, installed_peer


def version(package):
    result = subprocess.run(["dpkg-query", "-W", "-f", "${Version}", package],
                            check=False, capture_output=True, text=True, timeout=10)
    value = result.stdout.strip()
    return value if re.fullmatch(r"[a-zA-Z0-9~:.+_-]{1,80}", value) else "unavailable"


def trace_facts(trace, runtime, evidence):
    """Report only kernel identity classes, never addresses or paths."""
    rows = []
    for line in trace.splitlines():
        row = runtime["LOADER_ROW"].fullmatch(line)
        if row is None:
            rows.append("unrecognized")
        elif row[1] is None and row[2] in (None, "linux-vdso.so.1"):
            address = int(row[3], 16)
            kind = "named" if row[2] else "unnamed"
            if address == evidence["vdso"]:
                identity = "vdso"
            elif address == evidence["binary_base"]:
                identity = "executable"
            elif any(address in bases for bases in evidence["bases"].values()):
                identity = "other-file"
            else:
                identity = "unidentified"
            rows.append(f"{kind}-{identity}")
    return {"special_rows": rows, "mapped_files": len(evidence["mapped"])}


def transfer(executable, bundle, url):
    started = monotonic()
    result = subprocess.run([executable, "--disable", "--silent", "--proxy", "", "--http1.1",
                             "--tlsv1.2", "--cacert", bundle / "ca.pem",
                             "--capath", bundle / "empty-ca-directory", url],
                            env={}, capture_output=True, timeout=15)
    return {"exit": result.returncode, "body_matches": result.stdout == b"local",
            "milliseconds": round(1000 * (monotonic() - started))}


def main():
    report = {"packages": {p: version(p) for p in ("curl", "libcurl4t64", "libc6", "python3")}}
    try:
        python = subprocess.check_output(["/usr/bin/python3", "-I", "--version"], text=True, timeout=10).strip()
        report["launcher_python"] = python if re.fullmatch(r"Python [0-9.]{1,16}", python) else "unavailable"
        runtime = runpy.run_path(str(HERE / "curl-runtime.py"))
        with TemporaryDirectory() as temp, installed_peer(Path(temp), "local", verified=False) as (bundle, url):
            report["native_tls"] = transfer(bundle / "curl", bundle, url)
            curl_digest = hashlib.sha256(CURL.read_bytes()).hexdigest()
            ca_digest = hashlib.sha256((bundle / "ca.pem").read_bytes()).hexdigest()
            profile = runtime["inspect"](bundle, curl_digest, ca_digest)
            command = runtime["loader_command"](profile["libraries"])
            report["static_libraries"] = len(profile["libraries"])
            report["auxv"] = []
            for _ in range(4):
                raw, evidence = runtime["loader_snapshot"]([*command, "--list", bundle / "curl"],
                                                           bundle / "curl", runtime["ENVIRONMENT"])
                report["auxv"].append(trace_facts(raw, runtime, evidence))
            raw = runtime["encode"](profile)
            profile_file = Path(temp) / "expected.json"
            profile_file.write_bytes(raw)
            staged = Path(temp) / "reviewed"
            package = subprocess.run([HERE / "package-curl.sh", "--runtime-profile", profile_file,
                                      hashlib.sha256(raw).hexdigest(), CURL, curl_digest, staged,
                                      bundle / "ca.pem", ca_digest], capture_output=True, timeout=30)
            report["profile_stage_exit"] = package.returncode
            if package.returncode == 0:
                report["profile_tls"] = [transfer(staged / "curl-verified", staged, url) for _ in range(3)]
            else:
                report["profile_tls"] = "refused_before_launch"
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report["probe_error"] = type(error).__name__
    print("::notice title=Model runtime loopback and loader::" + json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main()
