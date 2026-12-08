"""Build the native advisory compiler from an exact commit and its isolated Cargo lock."""

import argparse
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import tomllib


INPUTS = ("Cargo.toml", "kernel", "m6/compiler", "docs/contracts/policy-manifest.schema.json",
          "rust-toolchain.toml")


def prepare(repo, commit, directory, target):
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("expected a full source commit")
    archive = subprocess.check_output(["git", "archive", "--format=tar", commit, "--", *INPUTS], cwd=repo)
    with tarfile.open(fileobj=BytesIO(archive), mode="r:") as source:
        source.extractall(directory, filter="data")
    tree_args = ["cargo", "tree", "--locked", "--target", target, "--manifest-path", "m6/compiler/Cargo.toml",
                 "-p", "writ-policy-compile", "-e", "normal,build,features", "--charset", "ascii",
                 "--format", "{p} [{f}]"]
    original_tree = subprocess.check_output(tree_args, cwd=directory)
    # Cargo hashes the absolute path of a path dependency outside a standalone
    # workspace. Keep both packages within this distribution workspace so its
    # identities depend only on the packages' repository-relative locations.
    root = directory / "Cargo.toml"
    original = tomllib.loads(root.read_text())
    workspace = re.split(r"(?m)^\[profile\.", root.read_text(), maxsplit=1)[0]
    workspace, count = re.subn(r"(?m)^members = \[.*\]$", 'members = ["kernel", "m6/compiler"]', workspace)
    expected = dict(original["workspace"], members=["kernel", "m6/compiler"])
    if count != 1 or tomllib.loads(workspace) != {"workspace": expected}:
        raise ValueError("unexpected release workspace manifest")
    root.write_text(workspace)
    package = directory / "m6/compiler/Cargo.toml"
    raw = package.read_text()
    manifest = tomllib.loads(raw)
    if manifest.pop("workspace", None) != {}:
        raise ValueError("unexpected compiler workspace metadata")
    raw = re.sub(r"(?m)^\[workspace\]$", "", raw)
    if tomllib.loads(raw) != manifest:
        raise ValueError("compiler package metadata changed during distribution preparation")
    package.write_text(raw)
    shutil.copyfile(directory / "m6/compiler/Cargo.lock", directory / "Cargo.lock")
    if subprocess.check_output(tree_args, cwd=directory) != original_tree:
        raise ValueError("distribution graph differs from the isolated compiler graph")


def build(repo, commit, output, evidence=None):
    compiler = subprocess.check_output(["rustc", "-vV"], text=True).splitlines()
    if "release: 1.99.1" not in compiler:
        raise ValueError("expected the pinned Rust 1.99.1 compiler")
    target, = [line.removeprefix("host: ") for line in compiler if line.startswith("host: ")]
    with TemporaryDirectory(prefix="writ-compiler-dist-") as scratch:
        root = Path(scratch)
        prepare(repo, commit, root, target)
        if evidence is None:
            subprocess.run(["cargo", "build", "--locked", "--release", "-p", "writ-policy-compile", "--target", target],
                           cwd=root, env={**os.environ, "CARGO_TARGET_DIR": str(root / "target")}, check=True)
        else:
            from service_cargo_bom import build as inventory_build
            inventory_build(root, target, "release", commit, evidence, "writ-policy-compile", compiler_workspace=True)
        binary = root / "target" / target / "release/writ-policy-compile"
        with output.open("xb") as destination, binary.open("rb") as source:
            try:
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fchmod(destination.fileno(), 0o500)
                os.fsync(destination.fileno())
            except BaseException:
                output.unlink()
                raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--link-evidence", type=Path, help="retain native Linux build units and link map")
    args = parser.parse_args()
    build(args.repo, args.source_commit, args.output, args.link_evidence)
