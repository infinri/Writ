"""Replay offline M6 fixture evidence in a disposable copy of an exact commit."""

import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib

from check_fixture_inputs import HERE, PROFILES, source_digest

ROOT = HERE.parents[1]


def run(output, cwd, *command):
    print("+", *command, flush=True)
    subprocess.run(command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, check=True)


def replay(source, output, python):
    publication = source / "m6/publication"
    passed = set()
    for profile in PROFILES:
        digest = source_digest(publication, profile)
        stem = publication / "fixtures" / profile
        record_path = stem.with_name(f"{profile}-result.json")
        record = json.loads(record_path.read_text())
        passed.update(record["passed"])
        record["implementation_digest"] = digest
        record_path.write_text(json.dumps(record, indent=2) + "\n")
        stem.with_suffix(".seal").write_text(digest + "\n")

    toolchain = tomllib.loads((source / "rust-toolchain.toml").read_text())
    pin = toolchain["toolchain"]["channel"]
    for tool in ("cargo", "rustc"):
        version = subprocess.check_output([tool, "--version"], cwd=source, text=True)
        if version.split()[1] != pin:
            raise ValueError(f"{tool} must be pinned to {pin}, got {version.strip()}")
    subprocess.run(
        [python, "-c", "from importlib.metadata import version; "
         "raise SystemExit(0 if version('jsonschema') == '4.23.0' else 1)"],
        cwd=source, check=True,
    )

    clean_fds = str(source / "m3/tools/run-with-clean-fds.sh")
    with (output / "replay.log").open("x") as log:
        run(log, source, "cargo", "--version")
        run(log, source, "rustc", "--version")
        run(
            log, source, clean_fds, "cargo", "test", "--locked",
            "--manifest-path", str(publication / "Cargo.toml"),
            "--test", "enforcement", "--test", "lifecycle",
        )
        deps_dir = source / "target/debug"
        run(log, source, "cargo", "build", "--locked", "-p", "writ-kernel", "-p", "writ-rpc")
        host_tests = source / "host-contract-tests"
        run(
            log, source, "rustc", "--edition", "2021", "-D", "warnings",
            "--test", "m5/host-contracts/lib.rs",
            "-L", f"dependency={deps_dir / 'deps'}",
            "--extern", f"writ_kernel={deps_dir / 'libwrit_kernel.rlib'}",
            "--extern", f"writ_rpc={deps_dir / 'libwrit_rpc.rlib'}",
            "-o", str(host_tests),
        )
        run(log, source, str(host_tests))
        run(
            log, source, python, "-m", "unittest", "discover", "-v",
            "-s", "docs/contracts/proposed", "-p", "test_host_adapter_contract.py",
        )
    verify_test_results((output / "replay.log").read_text(), passed)
    for profile in PROFILES:
        for suffix in (".seal", ".sources", "-result.json"):
            name = profile + suffix
            shutil.copyfile(publication / "fixtures" / name, output / name)


def verify_test_results(log, required):
    rust = re.findall(r"(?m)^test (?:\w+::)*(\w+) \.\.\. ok$", log)
    python = re.findall(r"(?m)^(\w+) \([^\n]+\) \.\.\. ok$", log)
    missing = required.difference(rust, python)
    if missing:
        raise ValueError(f"missing successful fixture tests: {', '.join(sorted(missing))}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="Git revision to export and test")
    parser.add_argument("output", type=Path, help="new directory for logs and review candidates")
    parser.add_argument("--python", required=True, help="absolute path to Python with the reviewed schema wheels")
    args = parser.parse_args()
    python = Path(args.python)
    if not python.is_absolute() or not os.access(python, os.X_OK):
        parser.error("--python must be the absolute path to an executable")
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{args.revision}^{{commit}}"],
        cwd=ROOT, text=True,
    ).strip()
    args.output.mkdir(mode=0o700)
    (args.output / "source-id").write_text(commit + "\n")
    with tempfile.TemporaryDirectory(prefix="writ-m6-fixture-replay-") as scratch:
        source = Path(scratch)
        archive = ["git", "archive", commit]
        with subprocess.Popen(archive, cwd=ROOT, stdout=subprocess.PIPE) as process:
            subprocess.run(["tar", "-xf", "-", "-C", source], stdin=process.stdout, check=True)
            if process.wait() != 0:
                raise subprocess.CalledProcessError(process.returncode, archive)
        # Keep local Cargo configuration for the approved offline vendor, but direct
        # build outputs into the temporary source tree used for this exact replay.
        os.environ["CARGO_TARGET_DIR"] = str(source / "target")
        replay(source, args.output, str(python))


if __name__ == "__main__":
    main()
