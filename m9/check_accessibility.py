"""Run the authenticated axe-core distribution against the installed hybrid UI."""

import argparse
import base64
from contextlib import closing, nullcontext
from dataclasses import asdict
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sqlite3
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from backup_fixture import BackupIdentity, SnapshotSources
from check_backup import BINDING_CONTRACT, BackupCheck
from durable_backup import capture_durable_backup
from operations_fixture import CONFIG_CONTRACT
from restore_workflow import Destination
from stage_restore import stage
from benchmark_ui import Browser, assert_view, prototype_package, start_process


def load_axe(archive, integrity):
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha512").digest()
        if integrity != "sha512-" + base64.b64encode(actual).decode("ascii"):
            raise ValueError("axe-core archive differs from its independently retained npm integrity")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as package:
            def member(name):
                entries = [item for item in package if item.name == "package/" + name]
                if len(entries) != 1 or not entries[0].isfile():
                    raise ValueError(f"missing or ambiguous axe-core member {name}")
                return package.extractfile(entries[0]).read()

            metadata = json.loads(member("package.json"))
            if metadata["name"] != "axe-core" or metadata["version"] != "4.11.0":
                raise ValueError("expected axe-core 4.11.0")
            return member("axe.min.js").decode("utf-8")


def audit(browser, script):
    browser.script(script)
    result = browser.call("/execute/async", {"args": [], "script": """
        const done = arguments[arguments.length - 1];
        window.axe.run(document).then(result => done({
          version: result.testEngine.version,
          passes: result.passes.map(rule => rule.id),
          incomplete: result.incomplete.map(rule => rule.id),
          violations: result.violations.map(rule => ({
            id: rule.id, impact: rule.impact, targets: rule.nodes.map(node => node.target)
          }))
        }), error => done({error: String(error)}));
    """})
    if result.get("version") != "4.11.0" or not result["passes"]:
        raise ValueError("axe-core did not complete the page audit")
    return result


def operational_inputs(root):
    config = root / "config.json"
    config.write_text(json.dumps({"contract": CONFIG_CONTRACT, "store_directory": "store",
                                  "backup_directory": "backups", "backup_keep": 7}))
    identity = BackupIdentity("accessibility", "trial", "a" * 40, 1, 1)
    ledger, snapshots = root / "ledger.sqlite", root / "snapshots.sqlite"
    for path in (ledger, snapshots):
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE records (value TEXT)")
            db.commit()
    backup = root / "backup.zip"
    budget = 64 * 1024
    plan = capture_durable_backup(
        backup, identity, nullcontext(SnapshotSources(identity, ledger, snapshots, b"trial audit")),
        max_payload_bytes=budget,
    )
    binding = root / "binding.json"
    binding.touch(mode=0o600)
    binding.write_text(json.dumps({"contract": BINDING_CONTRACT, "identity": asdict(identity),
                                   "target_schema_epoch": 1, "manifest_sha256": plan.manifest_sha256,
                                   "max_payload_bytes": budget}))
    staging = root / "stage.sqlite"
    destination = Destination((identity.tenant, identity.project), "rehearsal", 1)
    stage(BackupCheck.load(backup, binding), destination, staging)
    return config, backup, binding, staging, destination


def scan_themes(browser, script, reports, name):
    for theme in ("light", "dark"):
        browser.cdp("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme}])
        if not browser.script(f"return matchMedia('(prefers-color-scheme: {theme})').matches"):
            raise RuntimeError(f"browser did not apply {theme} theme")
        reports.setdefault(name, {})[theme] = audit(browser, script)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--integrity", required=True, help="independently retained npm dist.integrity")
    parser.add_argument("--driver", default="chromedriver")
    parser.add_argument("--binary")
    args = parser.parse_args()
    script = load_axe(args.archive, args.integrity)
    package = prototype_package("hybrid", "release-1")
    reports = {}
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        with ZipFile(BytesIO(package)) as archive:
            archive.extractall(root / "installed")
        config, backup, binding, staging, destination = operational_inputs(root)
        command = [sys.executable, "-B", str(root / "installed/ui_comparison.py"), "hybrid",
                   "--config", str(config), "--backup", str(backup), str(binding),
                   "--staging", str(staging), *destination.scope, destination.restore_target, "--verify-stores"]
        with (start_process(command, "--port={}") as (_, port),
              start_process([args.driver], "--port={}") as (_, driver_port)):
            browser = Browser(driver_port, args.binary, str(root / "profile"))
            try:
                for page, state in (("install", "current"), ("install", "rollback"), ("audit", "current"),
                                    ("audit", "changed"), ("restore", "current"), ("restore", "unavailable")):
                    route = f"/{page}?state={state}"
                    browser.navigate(f"http://127.0.0.1:{port}{route}")
                    assert_view(browser, page, state)
                    scan_themes(browser, script, reports, route)
                for status in ("verified", "unavailable"):
                    if status == "unavailable":
                        config.unlink()
                        staging.unlink()
                        backup.unlink()
                    staged_status = "Backup staged" if status == "verified" else "Restore status unavailable"
                    overview = subprocess.run([*command, "--json", "--page", "overview"], capture_output=True, timeout=5)
                    if overview.returncode != int(status == "unavailable"):
                        raise RuntimeError("installed operations overview returned an unexpected exit status")
                    overview_doc = json.loads(overview.stdout)
                    browser.navigate(f"http://127.0.0.1:{port}/api/overview")
                    if json.loads(browser.script("return document.body.innerText")) != overview_doc:
                        raise RuntimeError("installed operations overview differs between CLI and API")
                    for page, expected in (("overview", overview_doc["status"]), ("configuration", f"Configuration {status}"),
                                           ("backup", f"Backup {status}"), ("staging", staged_status)):
                        browser.navigate(f"http://127.0.0.1:{port}/{page}")
                        observed = browser.script("return document.querySelector('[role=status]').textContent")
                        if observed != expected:
                            raise RuntimeError(f"unexpected {page} projection: {observed}")
                        scan_themes(browser, script, reports, f"/{page} ({status})")
            finally:
                browser.close()
    print(json.dumps({"browser": browser.version, "archive_integrity": args.integrity,
                      "installed_package_sha256": hashlib.sha256(package).hexdigest(),
                      "pages": reports}, indent=2))
    return int(any(report["violations"] for themes in reports.values() for report in themes.values()))


if __name__ == "__main__":
    raise SystemExit(main())
