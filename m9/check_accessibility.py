"""Run the authenticated axe-core distribution against the installed hybrid UI."""

import argparse
import base64
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile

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
        command = [sys.executable, "-B", str(root / "installed/ui_comparison.py"), "hybrid"]
        with (start_process(command, "--port={}") as (_, port),
              start_process([args.driver], "--port={}") as (_, driver_port)):
            browser = Browser(driver_port, args.binary, str(root / "profile"))
            try:
                for page, state in (("install", "current"), ("install", "rollback"), ("audit", "current"),
                                    ("audit", "changed"), ("restore", "current"), ("restore", "unavailable")):
                    route = f"/{page}?state={state}"
                    browser.navigate(f"http://127.0.0.1:{port}{route}")
                    assert_view(browser, page, state)
                    reports[route] = audit(browser, script)
            finally:
                browser.close()
    print(json.dumps({"browser": browser.version, "archive_integrity": args.integrity,
                      "installed_package_sha256": hashlib.sha256(package).hexdigest(),
                      "pages": reports}, indent=2))
    return int(any(report["violations"] for report in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
