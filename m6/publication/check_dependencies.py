"""Check the reviewed, isolated D-051 Cargo graph and query OSV without exceptions."""

import argparse
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "kernel/tools"))
from check_deps import locked, osv  # noqa: E402

LOCK_SHA256 = "a45cbdf020655444dcd54e6b7d76b09da54a907e4b7e68d4e06b21dc716120f5"
GRAPH_SHA256 = "1924f64b55749631d5fc08f30d6324376d5d9ee1faf83b207b6cd122d6e226d4"


def resolved_graph(workspace):
    metadata = json.loads(subprocess.check_output([
        "cargo", "metadata", "--format-version", "1", "--locked", "--all-features",
        "--manifest-path", str(workspace / "Cargo.toml"),
    ], cwd=workspace))
    packages = {pkg["id"]: pkg for pkg in metadata["packages"]}
    labels = {key: f"{pkg['name']}@{pkg['version']}" for key, pkg in packages.items()}
    graph = {}
    for node in metadata["resolve"]["nodes"]:
        key = node["id"]
        pkg = packages[key]
        graph[labels[key]] = {
            "source": pkg["source"],
            "license": pkg["license"],
            "features": sorted(node["features"]),
            "dependencies": sorted([
                dependency["name"], labels[dependency["pkg"]],
                sorted((edge["kind"] or "normal", edge["target"] or "*")
                       for edge in dependency["dep_kinds"]),
            ] for dependency in node["deps"]),
        }
    return json.dumps(graph, sort_keys=True, separators=(",", ":")).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--osv-receipt", type=Path)
    args = parser.parse_args()
    lock = HERE / "Cargo.lock"
    lock_hash = hashlib.sha256(lock.read_bytes()).hexdigest()
    graph_hash = hashlib.sha256(resolved_graph(HERE)).hexdigest()
    if (lock_hash, graph_hash) != (LOCK_SHA256, GRAPH_SHA256):
        sys.exit(f"D-051 dependency review required (lock {lock_hash}, graph {graph_hash})")
    packages = locked(lock)
    receipt = args.osv_receipt
    findings = osv(packages, receipt=receipt)
    if receipt is not None:
        (receipt / "lock-sha256.txt").write_text(lock_hash + "\n")
        (receipt / "graph-sha256.txt").write_text(graph_hash + "\n")
        for advisory in sorted({item for ids in findings.values() for item in ids}):
            if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", advisory):
                continue
            try:
                with urllib.request.urlopen(f"https://api.osv.dev/v1/vulns/{advisory}", timeout=30) as response:
                    (receipt / f"{advisory}.json").write_bytes(response.read())
            except (urllib.error.URLError, TimeoutError) as error:
                print(f"OSV advisory detail unavailable for {advisory}: {error}", file=sys.stderr)
    if findings:
        sys.exit(f"D-051 dependency advisories: {findings}")
    print(f"D-051: exact lock and all-target features verified, {len(packages)} registry packages, no OSV advisories")


if __name__ == "__main__":
    main()
