"""Assemble the unsigned native service, offline compiler and local operator delivery."""

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from assemble_distribution import assemble, read_members
from migration_plan import unique_fields
from python_operator_runtime import COMMANDS, RECALL_FILES
from release_evidence import sha256
from runtime_bom import BOM_LIMIT, _pin, _read_regular
from service_cargo_bom import TRIPLES
from service_distribution_bom import unpack


# Keep the original relative paths used by the installed management procedures.
# These are definitions for the trusted store owners, with no deployment grants.
MANAGEMENT_SCHEMAS = tuple("m6/management/src/" + name for name in (
    "store.sql", "identity.sql", "installation_admins.sql", "memory_stewards.sql",
    "knowledge_curators.sql", "identity_audit_order.sql", "knowledge_operators.sql",
)) + tuple("m9/management/src/" + name for name in (
    "knowledge_policy.sql", "source_metadata.sql", "imports.sql", "source_health.sql",
    "source_lifecycle.sql", "installation_logging.sql",
))


def copy_input(path, target, *, elf_machine=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular build product")
        if elf_machine is not None:
            header = source.read(20)
            if (header[:7] != b"\x7fELF\x02\x01\x01"
                    or int.from_bytes(header[18:20], "little") != elf_machine):
                raise ValueError("operator or service does not match the native ELF target")
            source.seek(0)
        with target.open("xb") as staged:
            shutil.copyfileobj(source, staged)


def verify_notices(path, commit, target, build, installed):
    expected = {"index.json": {"source_commit": commit, "build_bom_sha256": build},
                "platform/index.json": {"source_commit": commit, "target": target, "build_bom_sha256": build, "installed_bom_sha256": installed}}
    with tarfile.open(path, "r:") as archive:
        seen = set()
        for member in archive:
            if member.name not in expected:
                continue
            if member.name in seen or not member.isfile() or member.size > BOM_LIMIT:
                raise ValueError("unexpected notice index")
            with archive.extractfile(member) as stream:
                index = json.loads(stream.read(), object_pairs_hook=unique_fields)
            if any(index.get(key) != value for key, value in expected[member.name].items()):
                raise ValueError("service notices differ from the native build or installation")
            seen.add(member.name)
        if seen != set(expected):
            raise ValueError("missing service or platform notice index")


def assemble_native(repo, commit, target, binaries, evidence, pins, output):
    if (target not in TRIPLES or len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit)
            or subprocess.check_output(["git", "rev-parse", "--verify", commit + "^{commit}"],
                                       cwd=repo, text=True).strip() != commit):
        raise ValueError("expected a supported Linux target and exact source commit")
    architecture = target.split("-", 1)[0]

    def source(path):
        return subprocess.check_output(["git", "show", commit + ":" + path], cwd=repo)

    bom = _read_regular(evidence / "service-distribution.cdx.json", BOM_LIMIT)
    doc, properties = unpack(bom, pins["bom"], runtime=True)
    root = doc["metadata"]["component"]
    if (properties.get("writ:source:commit") != commit or properties.get("writ:cargo:target") != target
            or properties.get("writ:target:architecture") != architecture
            or properties.get("writ:cargo:profile") != "release"
            or properties.get("writ:runtime:coverage") != "installed-service-and-resolved-elf-files"
            or root.get("type") != "file" or root.get("bom-ref") != "writ-serviced" or root["name"] != "writ-serviced"
            or len(root["hashes"]) != 1 or root["hashes"][0]["alg"] != "SHA-256"):
        raise ValueError("service inventory does not bind this native delivery")
    operator_files = read_members(source("m12/migration-fixtures/legacy-approval-operator-files.json"))
    with TemporaryDirectory(prefix="writ-linux-stage-") as work:
        stage = Path(work)
        members = dict(operator_files)
        for path, entry in operator_files.items():
            raw = source(path)
            if sha256(raw) != entry["sha256"]:
                raise ValueError("stopped-ledger operator differs from its source manifest")
            destination = stage / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
        for path in (*RECALL_FILES, *MANAGEMENT_SCHEMAS, "LICENSE", "THIRD-PARTY-NOTICES.md", "m12/migration-fixtures/install_policy_compiler.py",
                     "m12/migration-fixtures/install_inputs.py", "m12/migration-fixtures/LEGACY-APPROVAL-RECOVERY.md", "m9/access_review.py", "m9/knowledge_import.py",
                     "m9/management/README.md"):
            raw = source(path)
            (stage / path).parent.mkdir(parents=True, exist_ok=True)
            with (stage / path).open("xb") as item:
                item.write(raw)
            members[path] = {"mode": "0644", "sha256": sha256(raw)}
        for name, digest in [("writ-serviced", root["hashes"][0]["content"]),
                             ("writ-legacy-approval-lookup", pins["lookup"]), ("writ-policy-compile", pins["compiler"]),
                             ("writ-manage-local", pins["management"])]:
            (stage / "bin").mkdir(exist_ok=True)
            copy_input(binaries / name, stage / "bin" / name, elf_machine=TRIPLES[target])
            members["bin/" + name] = {"mode": "0755", "sha256": _pin(digest)}
        (stage / "share/writ").mkdir(parents=True)
        for name, pin in [("service-distribution.cdx.json", pins["bom"]), ("service-cargo-notices.tar", pins["notices"]),
                          ("operator-notices.tar", pins["operator-notices"])]:
            path = "share/writ/" + name
            copy_input(evidence / name, stage / path)
            members[path] = {"mode": "0644", "sha256": _pin(pin)}
        verify_notices(stage / "share/writ/service-cargo-notices.tar", commit, target,
                       _pin(properties["writ:inventory:build-sha256"]), _pin(properties["writ:inventory:installed-sha256"]))
        with tarfile.open(stage / "share/writ/operator-notices.tar", "r:") as archive:
            indexes = [entry for entry in archive if entry.name == "index.json"]
            if len(indexes) != 1 or not indexes[0].isfile() or indexes[0].size > BOM_LIMIT:
                raise ValueError("missing or ambiguous operator notice index")
            with archive.extractfile(indexes[0]) as stream:
                operators = json.load(stream, object_pairs_hook=unique_fields)
        if (operators["source_commit"] != commit or operators["target"] != target
                or operators["service_notices_sha256"] != pins["notices"]
                or {name: report["binary_sha256"] for name, report in operators["operators"].items()} != {
                    "writ-legacy-approval-lookup": pins["lookup"], "writ-policy-compile": pins["compiler"],
                    "writ-manage-local": pins["management"]}):
            raise ValueError("operator notices differ from the delivered binaries or platform")
        python_commands = operators["system_python"]["commands"]
        if set(python_commands) != set(COMMANDS):
            raise ValueError("system Python inventory does not cover all delivery entry points")
        for command, report in python_commands.items():
            if command not in report["delivery_files"] or any(
                name not in members or members[name]["sha256"] != digest
                for name, digest in report["delivery_files"].items()
            ):
                raise ValueError("system Python inventory differs from delivered source")
        files = (json.dumps(members, sort_keys=True, indent=2) + "\n").encode()
        assemble(stage, files, output)
        return files


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repo", type=Path, default=Path.cwd())
    cli.add_argument("--source-commit", required=True)
    cli.add_argument("--target", required=True, choices=TRIPLES)
    cli.add_argument("--binaries", required=True, type=Path)
    cli.add_argument("--evidence", required=True, type=Path)
    for name in ("bom", "notices", "lookup", "compiler", "management", "operator-notices"):
        cli.add_argument("--" + name + "-sha256", required=True)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    try:
        pins = {key: getattr(args, key.replace("-", "_") + "_sha256") for key in ("bom", "notices", "lookup", "compiler", "management", "operator-notices")}
        sys.stdout.buffer.write(assemble_native(args.repo, args.source_commit, args.target, args.binaries,
                                               args.evidence, pins, args.output))
    except (ValueError, OSError, KeyError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        cli.exit(1, f"Native delivery refused: {exc}\n")
