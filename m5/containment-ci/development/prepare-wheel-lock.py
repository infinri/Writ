"""Convert an approved PyPI dry-run report to a version- and hash-pinned wheel lock."""

import argparse
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


def normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def wheel_lock(report, required):
    resolved = {}
    for item in report["install"]:
        download = item["download_info"]
        url = urlsplit(download["url"])
        if (url.scheme != "https" or url.netloc != "files.pythonhosted.org"
                or not url.path.endswith(".whl")):
            raise ValueError("expected an official PyPI wheel URL")
        checksum = download["archive_info"]["hashes"]["sha256"]
        metadata = item["metadata"]
        name, version = metadata["name"], metadata["version"]
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.!+_-]*", version)
                or not re.fullmatch(r"[a-f0-9]{64}", checksum)):
            raise ValueError("invalid wheel name, version or SHA-256")
        key = normalized(name)
        if key in resolved:
            raise ValueError(f"duplicate package in wheel report: {key}")
        resolved[key] = (version, checksum)
    for name, expected in required:
        record = resolved.get(normalized(name))
        if record is None or record[0] != expected:
            raise ValueError(f"reviewed root missing or changed: {name}=={expected}")
    return "".join(f"{name}=={version} --hash=sha256:{checksum}\n"
                   for name, (version, checksum) in sorted(resolved.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--require", required=True, action="append", metavar="PACKAGE==VERSION")
    args = parser.parse_args()
    roots = [entry.partition("==") for entry in args.require]
    if any(not all(root) for root in roots):
        parser.error("--require must use PACKAGE==VERSION")
    try:
        result = wheel_lock(json.loads(args.report.read_text()),
                            [(name, version) for name, _, version in roots])
    except (ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    with args.output.open("x") as output:
        output.write(result)


if __name__ == "__main__":
    main()
