from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

from assemble_linux_delivery import MANAGEMENT_SCHEMAS, OPERATING_GUIDES, assemble_native
from release_evidence import sha256
from python_operator_runtime import ADMIN_FILES, COMMANDS, ENTERPRISE_COMMANDS, ENTERPRISE_MODULES, RECALL_FILES, RECEIVER_FILES, RESTORE_FILES
from python_stdlib import MEMBER as PYTHON_INVENTORY


class NativeDelivery(unittest.TestCase):
    def test_build_source_scope_elf_and_operator_inputs_are_bound_before_publication(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            repo = root / "repo"
            repo.mkdir()
            source = repo / "m12/migration-fixtures"
            source.mkdir(parents=True)
            (repo / "m9/management").mkdir(parents=True)
            (repo / "m8").mkdir()
            (repo / "m10/postgres").mkdir(parents=True)
            (repo / "approval-server").mkdir()
            (repo / "m9/ui_assets").mkdir(parents=True)
            (repo / "m6/management/src").mkdir(parents=True)
            (repo / "m9/management/src").mkdir(exist_ok=True, parents=True)
            for name in (*COMMANDS, *ENTERPRISE_COMMANDS, *ENTERPRISE_MODULES, *ADMIN_FILES, *RECALL_FILES, *RESTORE_FILES, *RECEIVER_FILES, *MANAGEMENT_SCHEMAS, *OPERATING_GUIDES, "m9/access_review.py", "m9/knowledge_import.py", "approval-server/README.md", "m9/management/README.md", "m9/ui_assets/management-help.html", "m9/ui_assets/common.css", "LICENSE", "SECURITY.md", "requirements-v2-docs.txt", "THIRD-PARTY-NOTICES.md"):
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(name)
            terms = "third-party-licenses/MPL-2.0.txt"
            (repo / terms).parent.mkdir()
            (repo / terms).write_bytes(b"committed terms")
            for name in ("local_audit_segment.py", "LEGACY-APPROVAL-RECOVERY.md", "stage_legacy_collision.py"):
                (source / name).write_text(name)
            for name in ("install_policy_compiler.py", "install_inputs.py"):
                (source / name).write_bytes(Path(__file__).with_name(name).read_bytes())
            static = "m12/migration-fixtures/stage_legacy_collision.py"
            local_audit = "m12/migration-fixtures/local_audit_segment.py"
            (source / "legacy-approval-operator-files.json").write_text(json.dumps({
                "m12/migration-fixtures/compact_local_ceremonies.py": {"sha256": sha256((source / "compact_local_ceremonies.py").read_bytes()), "mode": "0644"},
                "m12/migration-fixtures/recover_local_stores.py": {"sha256": sha256((source / "recover_local_stores.py").read_bytes()), "mode": "0644"},
                "m12/migration-fixtures/management_recovery.py": {"sha256": sha256((source / "management_recovery.py").read_bytes()), "mode": "0644"},
                local_audit: {"sha256": sha256((repo / local_audit).read_bytes()), "mode": "0644"},
                static: {"sha256": sha256((repo / static).read_bytes()), "mode": "0644"}}))
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                            "commit", "-qm", "distribution fixture"], cwd=repo, check=True)
            commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            target = "x86_64-unknown-linux-gnu"
            (repo / static).write_text("uncommitted content")
            (repo / terms).write_bytes(b"uncommitted terms")
            for name in ("writ-serviced", "writ-approval-server", "writ-policy-compile", "writ-legacy-approval-lookup", "writ-manage-local"):
                (root / name).write_bytes(b"\x7fELF\x02\x01\x01" + bytes(11) + bytes([62, 0]) + name.encode())
            service = sha256((root / "writ-serviced").read_bytes())
            props = {"writ:source:commit": commit, "writ:cargo:target": target, "writ:cargo:profile": "release",
                     "writ:inventory:build-sha256": "1" * 64, "writ:inventory:installed-sha256": "2" * 64,
                     "writ:target:architecture": "x86_64", "writ:runtime:coverage": "installed-service-and-resolved-elf-files"}
            doc = {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1, "components": [{"bom-ref": "test"}],
                   "dependencies": [], "metadata": {"component": {"type": "file", "name": "writ-serviced",
                   "bom-ref": "writ-serviced", "hashes": [{"alg": "SHA-256", "content": service}]},
                   "properties": [{"name": key, "value": value} for key, value in props.items()]}}
            (root / "service-distribution.cdx.json").write_text(json.dumps(doc))
            def write_notices(source_commit):
                with tarfile.open(root / "service-cargo-notices.tar", "w") as tar:
                    for path, index in [("index.json", {"source_commit": source_commit, "build_bom_sha256": "1"*64}),
                                        ("platform/index.json", {"source_commit": source_commit, "target": target, "build_bom_sha256": "1"*64,
                                                                 "installed_bom_sha256": "2"*64})]:
                        raw = json.dumps(index).encode()
                        member = tarfile.TarInfo(path)
                        member.size = len(raw)
                        tar.addfile(member, BytesIO(raw))
            write_notices(commit)
            files = {"bom": "service-distribution.cdx.json", "notices": "service-cargo-notices.tar",
                     "compiler": "writ-policy-compile", "lookup": "writ-legacy-approval-lookup", "management": "writ-manage-local", "approval": "writ-approval-server"}
            pins = {key: sha256((root / path).read_bytes()) for key, path in files.items()}
            def operator_notices(tar, *, late_needed=None, actual_notice=None, substitute_pin=False):
                interpreter = "/usr/bin/python3.12"
                extension = "/usr/lib/python3.12/lib-dynload/_sqlite3.so"
                package_name = "runtime-test"
                notice_path = "platform/debian/runtime-test/copyright"
                notice = b"test distribution terms"
                system_file = {"package": package_name, "sha256": "a" * 64}
                packages = {package_name: {"architecture": "amd64", "version": "1.0",
                            "copyright": notice_path, "common_licenses": []}}
                supply = json.dumps({"source_commit": commit, "target": target, "interpreter": interpreter,
                                     "search_paths": ["/usr/lib/python3.12"], "stdlib_files": [extension],
                                     "native_roots": [interpreter, extension], "native_packages": [package_name],
                                     "native_needed": {interpreter: {}, extension: late_needed or {}},
                                     "files": {interpreter: system_file, extension: system_file}, "packages": packages,
                                     "notices": {notice_path: sha256(notice)}, "bytecode_caches": {}, "aliases": {"/usr/bin/python3": interpreter},
                                     "unavailable_optional_extensions": {}}).encode()
                for name, data in [(PYTHON_INVENTORY, supply), (notice_path, actual_notice or notice)]:
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    tar.addfile(member, BytesIO(data))
                raw = json.dumps({"source_commit": commit, "target": target, "service_notices_sha256": pins["notices"],
                                  "system_python": {"interpreter": "/usr/bin/python3", "packages": packages, "files": {interpreter: system_file},
                                      "supplied": {"path": PYTHON_INVENTORY, "sha256": sha256(b"other" if substitute_pin else supply)},
                                      "commands": {name: {"system_files": [interpreter], "delivery_files": {
                                      name: sha256(subprocess.check_output(["git", "show", commit + ":" + name], cwd=repo))
                                  }} for name in COMMANDS + ENTERPRISE_COMMANDS}},
                                  "operators": {files[key]: {"binary_sha256": pins[key]}
                                                for key in ("compiler", "lookup", "management", "approval")}}).encode()
                member = tarfile.TarInfo("index.json")
                member.size = len(raw)
                tar.addfile(member, BytesIO(raw))
            with tarfile.open(root / "operator-notices.tar", "w") as tar:
                operator_notices(tar)
            pins["operator-notices"] = sha256((root / "operator-notices.tar").read_bytes())
            payload = root / "service.tar"
            manifest = json.loads(assemble_native(repo, commit, target, root, root, pins, payload))
            with tarfile.open(payload) as archive:
                self.assertEqual(set(archive.getnames()), set(manifest))
                self.assertEqual(manifest["bin/writ"], manifest["bin/writ-manage-local"])
                self.assertEqual(archive.extractfile(terms).read(), b"committed terms")
                self.assertEqual(archive.extractfile(static).read(), b"stage_legacy_collision.py")
                for item in archive.getmembers():
                    self.assertEqual(sha256(archive.extractfile(item).read()), manifest[item.name]["sha256"])
                    self.assertEqual(item.mode, 0o755 if item.name.startswith("bin/") else 0o644)
            # Execute using only the delivered modules and Python's standard library.
            delivery = root / "delivery"
            with tarfile.open(payload) as archive:
                archive.extractall(delivery, filter="data")
            prefix = root / "prefix"
            prefix.mkdir(mode=0o700)
            installed = delivery / "m12/migration-fixtures/install_policy_compiler.py"
            subprocess.run([sys.executable, "-E", "-s", "-B", str(installed),
                            str(delivery / "bin/writ-policy-compile"), "--root", str(prefix),
                            "--sha256", pins["compiler"], "--expected-current", "empty"],
                           cwd=prefix, capture_output=True, check=True)
            self.assertEqual(sha256((prefix / "writ-policy-compile").read_bytes()), pins["compiler"])
            refused = root / "refused.tar"
            for key in pins:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    assemble_native(repo, commit, target, root, root, {**pins, key: "f"*64}, refused)
                self.assertFalse(refused.exists())
            with self.assertRaises(ValueError):
                assemble_native(repo, commit, "aarch64-unknown-linux-gnu", root, root, pins, refused)
            for change, failure in [({"late_needed": {"liblate.so": "/usr/lib/missing.so"}}, "incomplete"),
                                    ({"actual_notice": b"other terms"}, "licence text differs"),
                                    ({"substitute_pin": True}, "runtime inventory digest differs")]:
                with tarfile.open(root / "operator-notices.tar", "w") as tar:
                    operator_notices(tar, **change)
                altered_pin = sha256((root / "operator-notices.tar").read_bytes())
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, failure):
                    assemble_native(repo, commit, target, root, root, {**pins, "operator-notices": altered_pin}, refused)
                self.assertFalse(refused.exists())
            write_notices("0" * 40)
            with self.assertRaisesRegex(ValueError, "notices differ"):
                assemble_native(repo, commit, target, root, root,
                                {**pins, "notices": sha256((root / files["notices"]).read_bytes())}, refused)
            (root / files["lookup"]).write_bytes(b"other build")
            with self.assertRaises(ValueError):
                assemble_native(repo, commit, target, root, root, pins, refused)
            self.assertFalse(refused.exists())
