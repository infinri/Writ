"""Exercise exact backup readback through CLI, API, and complete HTML."""

from contextlib import closing, nullcontext
from dataclasses import asdict
from functools import partial
from http.client import HTTPConnection
from http.server import HTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from backup_fixture import BackupIdentity, SnapshotSources
from benchmark_ui import prototype_package, start_process
from check_backup import BINDING_CONTRACT, BackupCheck
from durable_backup import capture_durable_backup
from restore_workflow import Destination
from stage_restore import check_staging
from ui_comparison import Handler


class BackupCheckTests(unittest.TestCase):
    def test_exact_backup_is_accessible_and_redacted_across_all_entry_points(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "private-backup.zip"
            binding = root / "private-binding.json"
            identity = BackupIdentity("private-tenant", "private-project", "a" * 40, 1, 1)
            ledger, snapshots = root / "ledger.sqlite", root / "snapshots.sqlite"
            for path in (ledger, snapshots):
                with closing(sqlite3.connect(path)) as sql:
                    sql.execute("CREATE TABLE records (content TEXT)")
                    sql.execute("INSERT INTO records VALUES ('private-content')")
                    sql.commit()
            budget = 64 * 1024
            plan = capture_durable_backup(
                archive, identity, nullcontext(SnapshotSources(identity, ledger, snapshots, b"private-audit")),
                max_payload_bytes=budget,
            )
            binding.touch(mode=0o600)
            binding.write_text(json.dumps({
                "contract": BINDING_CONTRACT, "identity": asdict(identity), "target_schema_epoch": 1,
                "manifest_sha256": plan.manifest_sha256, "max_payload_bytes": budget,
            }))
            package = prototype_package("hybrid", "release-1")
            self.assertEqual(package, prototype_package("hybrid", "release-1"))
            installed = root / "installed"
            with ZipFile(BytesIO(package)) as sources:
                sources.extractall(installed)

            delivery = os.environ.get("WRIT_TEST_NATIVE_DELIVERY")
            operators = Path(delivery) / "m9" if delivery else installed
            stage = root / "staged.sqlite"
            command = [sys.executable, "-B", str(operators / "stage_restore.py"),
                       str(archive), str(binding), str(stage), "--tenant", identity.tenant,
                       "--project", identity.project, "--target", "offline",
                       "--schema-epoch", str(identity.schema_epoch)]
            check_stage = [*command, "--verify-only"]
            missing = subprocess.run(check_stage, capture_output=True, timeout=5)
            self.assertEqual(missing.returncode, 1)
            self.assertEqual(json.loads(missing.stdout)["status"], "Restore status unavailable")
            self.assertFalse(stage.exists())
            for _ in range(2):
                staged = subprocess.run(command, check=True, capture_output=True, timeout=5)
                view = json.loads(staged.stdout)
                self.assertEqual(view["status"], "Backup staged")
                self.assertEqual(view["checks"]["Audit continuity"], "Pending")
                self.assertNotIn(b"private-", staged.stdout)
            verified = subprocess.run(check_stage, check=True, capture_output=True, timeout=5)
            self.assertEqual(verified.stdout, staged.stdout)
            store_check = subprocess.run([*command, "--verify-stores"], check=True, capture_output=True, timeout=5)
            physical = json.loads(store_check.stdout)
            self.assertEqual(physical["checks"]["SQLite integrity and foreign keys"], "Passed")
            self.assertEqual(physical["checks"]["Audit continuity"], "Pending")
            config = root / "private-config"
            config.write_text('{"secret":"private-config-canary"}')
            export_command = [sys.executable, "-B", str(installed / "ui_comparison.py"), "hybrid",
                              "--config", str(config), "--backup", str(archive), str(binding),
                              "--staging", str(stage), identity.tenant, identity.project, "offline",
                              "--verify-stores"]
            with patch.dict(os.environ, {"WRIT_DIAGNOSTICS_TEST_SECRET": "private-environment-canary"}):
                exported = subprocess.run([*export_command, "--page", "diagnostics", "--json"],
                                          capture_output=True, check=True, timeout=5)
                with start_process(export_command, "--port={}") as (_, port):
                    with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as client:
                        client.request("GET", "/overview")
                        self.assertIn(b'href="/api/diagnostics" download=', client.getresponse().read())
                        client.request("GET", "/api/diagnostics", headers={"Host": "other.example"})
                        refused = client.getresponse()
                        self.assertEqual(refused.status, 400)
                        refused.read()
                        client.request("GET", "/api/diagnostics?path=/ignored")
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.getheader("Content-Disposition"),
                                         'attachment; filename="writ-diagnostics.json"')
                        self.assertEqual(response.read(), exported.stdout)
            diagnostic_checks = json.loads(exported.stdout)["checks"]
            self.assertEqual(diagnostic_checks["Configuration"],
                             {"status": "unavailable", "diagnostic": "invalid-config-fields"})
            self.assertEqual(diagnostic_checks["Backup"], {"status": "verified"})
            self.assertEqual(diagnostic_checks["Restore staging"]["checks"], physical["checks"])
            self.assertNotIn(b"private-", exported.stdout)
            wrong_target = check_stage.copy()
            wrong_target[wrong_target.index("--target") + 1] = "different"
            refused_check = subprocess.run(wrong_target, capture_output=True, timeout=5)
            self.assertEqual(refused_check.returncode, 1)
            self.assertEqual(refused_check.stdout, missing.stdout)
            backup_check = BackupCheck.load(archive, binding)
            destination = Destination((identity.tenant, identity.project), "offline", 1)
            read_stage = partial(check_staging, backup_check, destination, stage, verify_stores=True)
            handler = partial(Handler, mode="hybrid", staging_check=read_stage)
            with HTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    with closing(HTTPConnection(*server.server_address, timeout=3)) as connection:
                        connection.request("GET", "/api/staging?target=other")
                        self.assertEqual(connection.getresponse().read(), store_check.stdout)
                        connection.request("GET", "/staging?state=recheck")
                        self.assertIn(b"Backup staged", connection.getresponse().read())
                        connection.request("GET", "/api/staging", headers={"Host": "other.example"})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 400)
                        response.read()
                finally:
                    server.shutdown()
                    thread.join()
            wrong = command.copy()
            wrong[wrong.index("--project") + 1] = "other"
            refused = subprocess.run(wrong, capture_output=True, timeout=5)
            self.assertEqual(refused.returncode, 1)
            self.assertEqual(refused.stdout, b"")
            stage.chmod(0o644)
            self.assertEqual(subprocess.run(command, capture_output=True, timeout=5).returncode, 1)

            backup = BackupCheck.load(archive, binding)
            handler = partial(Handler, mode="hybrid", backup_check=backup)
            with HTTPServer(("127.0.0.1", 0), handler) as server:
                with closing(HTTPConnection(*server.server_address, timeout=3)) as connection:
                    thread = Thread(target=server.serve_forever)
                    thread.start()
                    self.addCleanup(thread.join)
                    try:
                        def get(path, *, host=None):
                            headers = {} if host is None else {"Host": host}
                            connection.request("GET", path, headers=headers)
                            response = connection.getresponse()
                            return response.status, response.read()

                        self.assertIn(b'href="/backup"', get("/install")[1])
                        with patch.object(BackupCheck, "check") as read:
                            self.assertEqual(get("/api/backup", host="other.example")[0], 400)
                            read.assert_not_called()
                        for diagnostic in (None, "archive-missing", "archive-conflict"):
                            code, html = get("/backup?state=recheck&path=/ignored.zip")
                            self.assertEqual(code, 200)
                            code, api = get("/api/backup?path=/ignored.zip")
                            self.assertEqual(code, 200)
                            cli = subprocess.run(
                                [sys.executable, "-B", str(operators / "check_backup.py"),
                                 str(archive), str(binding)],
                                capture_output=True, check=False, timeout=3,
                            )
                            self.assertEqual(api, cli.stdout)
                            self.assertEqual(cli.returncode, int(diagnostic is not None))
                            self.assertEqual(json.loads(api)["diagnostic"], diagnostic)
                            self.assertIn(b'href="/backup?state=recheck"', html)
                            status = b"Backup verified" if diagnostic is None else b"Backup unavailable"
                            self.assertIn(b'<p role="status">' + status + b'</p>', html)
                            for secret in (b"private-", b"ledger.sqlite", b"snapshots.sqlite",
                                           plan.manifest_sha256.encode()):
                                self.assertNotIn(secret, html)
                                self.assertNotIn(secret, api)
                            if diagnostic is None:
                                archive.unlink()
                            elif diagnostic == "archive-missing":
                                archive.touch(mode=0o600)
                                archive.write_bytes(b"corrupt")
                    finally:
                        server.shutdown()

            binding.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private regular file"):
                BackupCheck.load(archive, binding)
