"""Assemble the unsigned native service, offline compiler and local operator delivery."""

import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from assemble_distribution import read_members
from assemble_postgres_schema import stage_enterprise_products
from assemble_profile import INVENTORY as PROFILE_INVENTORY, add_product_bom, assemble_profile
from migration_plan import unique_fields
from python_operator_runtime import ADMIN_FILES, COMMANDS, ENTERPRISE_COMMANDS, PYTHON, RECALL_FILES, RECEIVER_FILES, RESTORE_FILES
from python_stdlib import INVENTORY_LIMIT, MEMBER as PYTHON_INVENTORY
from release_evidence import sha256
from runtime_bom import BOM_LIMIT, _pin, _read_regular
from service_cargo_bom import TRIPLES
from service_distribution_bom import unpack


# Keep the original relative paths used by the installed management procedures.
# These are definitions for the trusted store owners, with no deployment grants.
MANAGEMENT_SCHEMAS = tuple("m6/management/src/" + name for name in (
    "store.sql", "audit_replica.sql", "audit_workflow.sql", "identity.sql", "installation_admins.sql", "memory_stewards.sql",
    "project_dispositions.sql", "contract_registry.sql", "pack_registry.sql", "local_administration.sql", "knowledge_curators.sql", "identity_audit_order.sql", "knowledge_operators.sql",
)) + tuple("m9/management/src/" + name for name in (
    "knowledge_policy.sql", "knowledge_authority_ranks.sql", "source_metadata.sql", "imports.sql", "source_health.sql",
    "source_lifecycle.sql", "source_deletion.sql", "source_deletion_authority.sql", "source_purge.sql",
    "browser_session.sql", "installation_logging.sql", "operations_catalog.sql", "operations_observations.sql",
)) + (
    "m9/administration_authority.sql", "m9/integration_configuration.sql", "m9/project_disposition.sql",
    "m9/key_custody.sql",
    "m6/publication/src/store.sql", "m6/publication/src/management.sql",
)

# Product controls and operating procedures shipped to self-hosted recipients.
OPERATING_GUIDES = (
    "docs/operations/deployment.md", "docs/operations/incident-and-recovery.md",
    "docs/security/ENTERPRISE-READINESS.md", "docs/security/threat-model.md",
    "docs/control-center/trust-and-authorization.md", "docs/control-center/audit-and-observability.md",
    "m12/migration-fixtures/README.md",
)


def distribution_licences(repo, commit):
    """Ship the reviewed notice directory from the same Git tree as the binaries."""
    directory = "third-party-licenses/"
    tree = subprocess.check_output(["git", "ls-tree", "-z", "-r", commit, "--", directory], cwd=repo)
    paths = []
    for row in tree.split(b"\0"):
        if not row:
            continue
        entry, path = row.decode("ascii").split("\t", 1)
        if (entry.split()[:2] != ["100644", "blob"]
                or not re.fullmatch(r"third-party-licenses/[a-zA-Z0-9._+-]+\.txt", path)):
            raise ValueError("unexpected third-party licence entry")
        paths.append(path)
    if not paths:
        raise ValueError("missing third-party licence texts")
    return paths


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


def verify_python(archive, service_archive, python, commit, target):
    def member_bytes(archive, name, limit):
        matches = [item for item in archive.getmembers() if item.name == name]
        if len(matches) != 1 or not matches[0].isfile() or not 0 < matches[0].size <= limit:
            raise ValueError("missing or ambiguous Python notice member: " + name)
        with archive.extractfile(matches[0]) as stream:
            return stream.read()

    pointer = python["supplied"]
    raw = member_bytes(archive, PYTHON_INVENTORY, INVENTORY_LIMIT)
    if pointer != {"path": PYTHON_INVENTORY, "sha256": sha256(raw)}:
        raise ValueError("Python runtime inventory digest differs")
    inventory = json.loads(raw, object_pairs_hook=unique_fields)
    packages, files = inventory["packages"], inventory["files"]
    stdlib = set(inventory["stdlib_files"])
    roots = set(inventory["native_roots"])
    native = inventory["native_needed"]
    unavailable = inventory["unavailable_optional_extensions"]
    observed = {path for command in python["commands"].values() for path in command["system_files"]}
    if (inventory["source_commit"] != commit or inventory["target"] != target
            or python["packages"] != packages or not stdlib or not roots.intersection(stdlib)
            or python["interpreter"] != PYTHON or inventory["aliases"].get(PYTHON, PYTHON) != inventory["interpreter"]
            or inventory["interpreter"] not in roots.intersection(observed) or not inventory["search_paths"]
            or not roots <= stdlib | {inventory["interpreter"]}
            or files.keys() != stdlib | native.keys() | observed
            or python["files"] != {path: files[path] for path in observed}
            or not roots.issubset(native.keys() | unavailable.keys())
            or set(inventory["native_packages"]) != {files[p]["package"] for p in native.keys() | unavailable.keys()}
            or any(path in native or path in observed or path not in roots or not detail["missing"]
                   or not detail["needed"] or Path(path).parent.name != "lib-dynload"
                   or not Path(path).name.startswith("_tkinter.") for path, detail in unavailable.items())
            or not all(set(edges.values()) <= native.keys() for edges in native.values())):
        raise ValueError("incomplete system Python runtime inventory")
    architecture = {"x86_64": "amd64", "aarch64": "arm64"}[target.split("-", 1)[0]]
    for path, details in files.items():
        if (not Path(path).is_absolute() or ".." in Path(path).parts or details["package"] not in packages
                or packages[details["package"]]["architecture"] not in (architecture, "all")):
            raise ValueError("invalid installed Python package or file")
        _pin(details["sha256"])
    for path, cache in inventory["bytecode_caches"].items():
        if not Path(path).is_absolute() or cache["source"] not in stdlib:
            raise ValueError("unattributed Python bytecode")
        _pin(cache["sha256"])
    if not set(inventory["aliases"].values()) <= files.keys() | inventory["bytecode_caches"].keys():
        raise ValueError("unattributed Python file alias")

    notices = inventory["notices"]
    required = set()
    for owner, package in packages.items():
        if (not package["version"] or package["copyright"] != "platform/debian/" + owner.replace(":", "/") + "/copyright"
                or any(Path(name).parent != Path("platform/debian/common-licenses") for name in package["common_licenses"])):
            raise ValueError("missing Python runtime package identity or licence")
        required.update([package["copyright"], *package["common_licenses"]])
    if notices.keys() != required:
        raise ValueError("missing Python runtime licence commitment")
    local = set(archive.getnames())
    with tarfile.open(service_archive, "r:") as shared:
        for name, digest in notices.items():
            data = member_bytes(archive if name in local else shared, name, BOM_LIMIT)
            if sha256(data) != _pin(digest):
                raise ValueError("Python runtime licence text differs")


def assemble_native(repo, commit, target, binaries, evidence, pins, output, *, deployment="local"):
    if deployment not in ("local", "enterprise"):
        raise ValueError("unsupported native deployment profile")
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
        sources = (
            *distribution_licences(repo, commit), *COMMANDS, *ADMIN_FILES, *RECALL_FILES, *RESTORE_FILES, *RECEIVER_FILES,
            *MANAGEMENT_SCHEMAS, *OPERATING_GUIDES, "LICENSE", "SECURITY.md", "THIRD-PARTY-NOTICES.md",
            "requirements-v2-docs.txt", "m12/migration-fixtures/install_inputs.py",
            "m12/migration-fixtures/LEGACY-APPROVAL-RECOVERY.md", "approval-server/README.md",
            "m9/management/README.md", "m9/ui_assets/management-help.html", "m9/ui_assets/common.css",
        )
        for path in sorted(set(sources) - members.keys()):
            raw = source(path)
            (stage / path).parent.mkdir(parents=True, exist_ok=True)
            with (stage / path).open("xb") as item:
                item.write(raw)
            members[path] = {"mode": "0644", "sha256": sha256(raw)}
        for name, digest in [("writ-serviced", root["hashes"][0]["content"]),
                             ("writ-legacy-approval-lookup", pins["lookup"]), ("writ-policy-compile", pins["compiler"]),
                             ("writ-manage-local", pins["management"]), ("writ-approval-server", pins["approval"])]:
            (stage / "bin").mkdir(exist_ok=True)
            copy_input(binaries / name, stage / "bin" / name, elf_machine=TRIPLES[target])
            members["bin/" + name] = {"mode": "0755", "sha256": _pin(digest)}
        # The public V2 CLI and the local management service invoke the same
        # reviewed executable. The signed archive contains regular files only.
        copy_input(stage / "bin/writ-manage-local", stage / "bin/writ")
        members["bin/writ"] = dict(members["bin/writ-manage-local"])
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
            verify_python(archive, stage / "share/writ/service-cargo-notices.tar", operators["system_python"], commit, target)
        if (operators["source_commit"] != commit or operators["target"] != target
                or operators["service_notices_sha256"] != pins["notices"]
                or {name: report["binary_sha256"] for name, report in operators["operators"].items()} != {
                    "writ-legacy-approval-lookup": pins["lookup"], "writ-policy-compile": pins["compiler"],
                    "writ-manage-local": pins["management"], "writ-approval-server": pins["approval"]}):
            raise ValueError("operator notices differ from the delivered binaries or platform")
        python_commands = operators["system_python"]["commands"]
        # The embedded SBOM covers the delivered products and evidence. The
        # external file SBOM also covers the profile and the embedded SBOM itself.
        timestamp = subprocess.check_output(["git", "show", "-s", "--format=%ct", commit], cwd=repo)
        created = datetime.fromtimestamp(int(timestamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sbom_path = "share/writ/native-products.cdx.json"
        add_product_bom(stage, members, sbom_path, created)
        profile = {"contract": "writ-distribution-profile/1", "source_commit": commit, "profile": deployment,
                   "target": target, "components": {"writ-linux-service-operators": {
                       "delivery": "shipped", "version": commit, "members": members, "sbom": sbom_path,
                       "licence_materials": ["LICENSE", "THIRD-PARTY-NOTICES.md",
                                            "share/writ/service-cargo-notices.tar", "share/writ/operator-notices.tar"],
                       "licence_disposition": "The accompanying archives record the selected source and system terms. "
                                              "This assembly is for release review."}}}
        if deployment == "enterprise":
            profile["components"].update(stage_enterprise_products(stage, repo, commit, created, members))
        if set(python_commands) != set(COMMANDS + ENTERPRISE_COMMANDS):
            raise ValueError("system Python inventory does not cover all delivery entry points")
        selected_commands = COMMANDS + ENTERPRISE_COMMANDS if deployment == "enterprise" else COMMANDS
        shipped = {path: entry for component in profile["components"].values()
                   for path, entry in component["members"].items()}
        for command in selected_commands:
            inputs = python_commands[command]["delivery_files"]
            if command not in inputs or any(
                name not in shipped or shipped[name]["sha256"] != digest for name, digest in inputs.items()
            ):
                raise ValueError("system Python inventory differs from delivered source")
        review = (json.dumps(profile, sort_keys=True, indent=2) + "\n").encode()
        (stage / PROFILE_INVENTORY).write_bytes(review)
        return assemble_profile(stage, output, expected=sha256(review), commit=commit, profile=deployment, target=target)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--profile", choices=("local", "enterprise"), default="local")
    cli.add_argument("--repo", type=Path, default=Path.cwd())
    cli.add_argument("--source-commit", required=True)
    cli.add_argument("--target", required=True, choices=TRIPLES)
    cli.add_argument("--binaries", required=True, type=Path)
    cli.add_argument("--evidence", required=True, type=Path)
    for name in ("bom", "notices", "lookup", "compiler", "management", "approval", "operator-notices"):
        cli.add_argument("--" + name + "-sha256", required=True)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    try:
        pins = {key: getattr(args, key.replace("-", "_") + "_sha256") for key in ("bom", "notices", "lookup", "compiler", "management", "approval", "operator-notices")}
        sys.stdout.buffer.write(assemble_native(args.repo, args.source_commit, args.target, args.binaries,
                                               args.evidence, pins, args.output, deployment=args.profile))
    except (ValueError, OSError, KeyError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        cli.exit(1, f"Native delivery refused: {exc}\n")
