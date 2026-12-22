"""Attribute the system CPython runtime used by the delivered native Linux operator scripts."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from assemble_distribution import read_members
from service_distribution_bom import binary_digest
from python_stdlib import supplied_runtime

PYTHON = "/usr/bin/python3"
RECALL_FILES = tuple("m8/" + name for name in (
    "reconcile_source.py", "inspect_memory.py", "durable_recall.py", "manage_removal.py", "management_fixture.py",
    "projection_fixture.py", "projection_snapshot.py", "recall_fixture.py",
))
ADMIN_FILES = ("m9/browser_telemetry.py", "m9/browser_presentation.py", "m9/browser_upload.py", "m9/integration_configuration.py", "m9/project_disposition.py")
RESTORE_FILES = tuple("m9/" + name for name in (
    "backup_fixture.py", "check_backup.py", "check_config.py", "durable_backup.py", "durable_restore.py",
    "install_fixture.py", "operations_fixture.py", "restore_preview.py", "restore_workflow.py", "stage_restore.py",
))
# Shared migration_plan.py and install_inputs.py already ship with the stopped-store
# operators and compiler. Include the rest of the installed release receiver.
RECEIVER_FILES = tuple("m12/migration-fixtures/" + name for name in (
    "assemble_distribution.py", "assemble_profile.py", "distribution_provenance.py",
    "installed_release.py", "native_distribution_stage.py", "native_image.py", "release_bom.py",
    "release_evidence.py", "release_review.py", "runtime_bom.py", "staged_bom.py",
)) + ("m0/writ_m0/audit/cypher.py",)
ENTERPRISE_MODULES = ("m10/postgres/merge_history.py",)
ENTERPRISE_COMMANDS = tuple("m10/postgres/" + name for name in (
    "load_sqlite_archive.py", "controlled_history.py", "convert_receipts.py", "install_history.py",
    "verify_audit_tombstone.py", "native_recovery.py", "reconcile_source_set.py",
))
COMMANDS = (
    "m8/inspect_memory.py",
    "m8/reconcile_source.py",
    "m12/migration-fixtures/import_v1.py",
    "m12/migration-fixtures/install_policy_compiler.py",
    "m12/migration-fixtures/distribution_provenance.py",
    "m12/migration-fixtures/local_audit_segment.py",
    "m12/migration-fixtures/compact_local_ceremonies.py",
    "m12/migration-fixtures/recover_local_stores.py",
    "m12/migration-fixtures/scheduled_backup.py",
    "m12/migration-fixtures/management_recovery.py",
    "m12/migration-fixtures/owner_recovery.py",
    "m12/migration-fixtures/stage_legacy_collision.py",
    "m9/access_review.py",
    "m9/browser_management.py",
    "m9/check_backup.py",
    "m9/check_config.py",
    "m9/stage_restore.py",
    "m9/collect_operations.py",
    "m9/installation_admin.py",
    "m9/key_custody.py",
    "m9/knowledge_import.py",
)

# Use a fresh isolated interpreter per entry point. Empty bytecode caches force
# the measured imports to come from the installed source files. Built-in and
# frozen modules are covered by the interpreter and its mapped ELF objects.
PROBE = """
import contextlib, json, os, runpy, sys
entry = sys.argv[1]
search = list(sys.path)
sys.path.insert(0, os.path.dirname(entry))
sys.argv = [entry, '--help']
with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
    try:
        runpy.run_path(entry, run_name='__main__')
    except SystemExit as ex:
        if ex.code != 0:
            raise
files = {os.path.realpath(sys.executable)}
for mod in tuple(sys.modules.values()):
    path = getattr(getattr(mod, '__spec__', None), 'origin', None)
    if path and path not in ('frozen', 'built-in'):
        files.add(os.path.realpath(path))
with open('/proc/self/maps') as maps:
    for line in maps:
        fields = line.strip().split(None, 5)
        if 'x' in fields[1] and len(fields) == 6 and fields[5].startswith('/'):
            files.add(os.path.realpath(fields[5]))
print(json.dumps({'architecture': os.uname().machine, 'version': sys.version,
                  'search': search, 'tag': sys.implementation.cache_tag, 'files': sorted(files)}))
"""


def installed_inputs(repo, commit, target):
    def source(name):
        return subprocess.check_output(["git", "show", commit + ":" + name], cwd=repo)

    stopped = read_members(source("m12/migration-fixtures/legacy-approval-operator-files.json"))
    sources = set(COMMANDS + ENTERPRISE_COMMANDS + ENTERPRISE_MODULES) | set(ADMIN_FILES + RECALL_FILES + RESTORE_FILES + RECEIVER_FILES) | {"m12/migration-fixtures/install_inputs.py"}
    sources.update(name for name in stopped if name.endswith(".py"))
    files = {}
    commands = {}
    platform = None
    with TemporaryDirectory(prefix="writ-python-operators-") as directory:
        root = Path(directory)
        for name in sorted(sources):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source(name))
        for name in COMMANDS + ENTERPRISE_COMMANDS:
            probe = subprocess.check_output([
                PYTHON, "-I", "-S", "-B", "-X", f"pycache_prefix={root / 'cache'}",
                "-c", PROBE, str(root / name),
            ], cwd=root, env={"PATH": os.defpath, "LC_ALL": "C"}, timeout=30)
            result = json.loads(probe)
            if result["architecture"] != target.split("-", 1)[0]:
                raise ValueError("system Python does not match the delivery architecture")
            identity = (result["version"], result["search"], result["tag"])
            if platform is not None and platform != identity:
                raise ValueError("command observations used different Python installations")
            platform = identity
            loaded = {}
            system = []
            for origin in map(Path, result["files"]):
                if origin.is_relative_to(root):
                    relative = origin.relative_to(root).as_posix()
                    if relative not in sources:
                        raise ValueError("unexpected operator module in the staged delivery")
                    loaded[relative] = binary_digest(origin)
                else:
                    if not origin.is_absolute() or not origin.is_file():
                        raise ValueError("missing system Python runtime input")
                    if str(origin) not in files:
                        files[str(origin)] = binary_digest(origin)
                    system.append(str(origin))
            loaded[name] = binary_digest(root / name)
            commands[name] = {"delivery_files": loaded, "system_files": system}
        supplied, digests = supplied_runtime(result["architecture"], PYTHON, result["search"], result["tag"],
                                             [root / name for name in sorted(sources)], files)
        for name, digest in files.items():
            if name in digests and digests[name] != digest:
                raise ValueError("system Python changed after command observation")
            digests[name] = digest
    return ({"interpreter": PYTHON, "version": result["version"], "commands": commands,
             "coverage": "isolated-command-startup-and-executable-mappings"}, supplied, digests)
