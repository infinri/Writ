"""Prepare or verify an unsigned in-toto Statement for a staged CycloneDX inventory."""

import argparse
import json
from pathlib import Path
import re
import sys

from runtime_bom import BOM_LIMIT, _read_regular
from staged_bom import staged_bom


def staged_attestation(root, bom, *, expected_package_sha256, archive_name, created):
    """Bind the reviewed archive to the inventory reproduced from its staged bytes."""
    if type(archive_name) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}", archive_name) is None:
        raise ValueError("expected a release archive filename")
    expected = staged_bom(root, expected_package_sha256=expected_package_sha256, created=created)
    if type(bom) is not bytes or bom != expected:
        raise ValueError("CycloneDX document differs from the staged archive")
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": archive_name, "digest": {"sha256": expected_package_sha256}}],
        "predicateType": "https://cyclonedx.org/bom",
        "predicate": json.loads(expected),
    }
    return (json.dumps(statement, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-root", required=True, type=Path)
    parser.add_argument("--package-sha256", required=True)
    parser.add_argument("--archive-name", required=True)
    parser.add_argument("--created", required=True)
    parser.add_argument("--bom", required=True, type=Path)
    parser.add_argument("--verify", type=Path, metavar="IN_TOTO_STATEMENT")
    args = parser.parse_args()
    try:
        expected = staged_attestation(
            args.stage_root, _read_regular(args.bom, BOM_LIMIT),
            expected_package_sha256=args.package_sha256, archive_name=args.archive_name, created=args.created,
        )
        if args.verify is None:
            sys.stdout.buffer.write(expected)
        elif _read_regular(args.verify, BOM_LIMIT) != expected:
            raise ValueError("in-toto Statement differs from the staged archive and inventory")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
