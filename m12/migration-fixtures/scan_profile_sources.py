"""Run Writ's credential rule on verified source members of a staged release image."""

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from assemble_distribution import open_member, read_members


SCANNER = Path(__file__).resolve().parents[2] / "bin/lib/analyzers-regex.sh"
LANGUAGES = {".py": "python", ".sql": "sql", ".rs": "rust", ".sh": "shell",
             ".go": "go", ".js": "javascript"}
RULE = "SEC-CRYPTO-KEY-001"


def scan(root, manifest):
    paths = read_members(manifest.read_bytes())
    scanned, findings = {}, []
    with TemporaryDirectory() as temp, ExitStack() as inputs:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        inputs.callback(os.close, directory)
        for name, entry in sorted(paths.items()):
            ext = Path(name).suffix
            if ext not in LANGUAGES:
                continue
            # The scanner consumes paths. Keep its input immutable and separate
            # from the installation, including files named like source fixtures.
            sample = Path(temp) / ("member" + ext)
            with ExitStack() as member, sample.open("wb") as out:
                shutil.copyfileobj(open_member(member, directory, name), out)
            with sample.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != entry["sha256"]:
                raise ValueError(f"source differs from reviewed manifest: {name}")
            result = subprocess.check_output([
                "bash", "-eu", "-c", '. "$1"; analyze_all_regex_scanners "$2" "$3"',
                "scan", SCANNER, sample, LANGUAGES[ext],
            ])
            scanned[name] = digest
            for line in result.splitlines():
                row = json.loads(line)
                if row["rule"] == RULE:
                    findings.append({"file": name, "line": row["line"], "tool": row["tool"]})
    if not scanned:
        raise ValueError("the selected profile contains no supported source members")
    return {"rule": RULE, "scanned": scanned, "findings": findings}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--files", type=Path, required=True)
    args = parser.parse_args()
    report = scan(args.root, args.files)
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(int(bool(report["findings"])))
