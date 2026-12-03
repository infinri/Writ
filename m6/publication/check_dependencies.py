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

REVIEWED = {
    "publication": (
        "3f4b016c672eb353a12daf1dfced24213650733b66b156f6cea98606df0ceb9d",
        "3cb41cabc9eedf261287e62ebe76e6a68069b9f210b6a15273bd48befd1a64fb",
    ),
    "management": (
        "716d83a71e53bacaeb0ec2642d0010c27e7438c7775b1ee11c57536c72e0872c",
        "550959f1462686761c5fcc455f9db1f9e1d30512567b860edb60045ac6e70c55",
    ),
}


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
    fingerprints = {}
    closures = {}
    for lab, expected in REVIEWED.items():
        workspace = HERE.parent / lab
        lock = workspace / "Cargo.lock"
        lock_hash = hashlib.sha256(lock.read_bytes()).hexdigest()
        graph_hash = hashlib.sha256(resolved_graph(workspace)).hexdigest()
        if (lock_hash, graph_hash) != expected:
            sys.exit(f"D-051 dependency review required for {lab} (lock {lock_hash}, graph {graph_hash})")
        fingerprints[lab] = {"lock": lock_hash, "graph": graph_hash}
        closures[lab] = locked(lock)
    packages = closures["publication"]
    if packages != closures["management"]:
        sys.exit("D-051 dependency review required for differing registry closures")
    receipt = args.osv_receipt
    findings = osv(packages, receipt=receipt)
    if receipt is not None:
        (receipt / "lock-sha256.txt").write_text(fingerprints["publication"]["lock"] + "\n")
        (receipt / "graph-sha256.txt").write_text(fingerprints["publication"]["graph"] + "\n")
        (receipt / "reviewed-fingerprints.json").write_text(json.dumps(fingerprints, indent=2) + "\n")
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
    print(f"D-051: both exact locks and all-target feature graphs verified, {len(packages)} registry packages, no OSV advisories")


if __name__ == "__main__":
    main()
