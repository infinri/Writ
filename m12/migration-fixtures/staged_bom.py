"""Produce or verify a CycloneDX file inventory of a reviewed Writ archive."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from uuid import NAMESPACE_URL, uuid5

from installed_release import staged_release_files
from runtime_bom import BOM_LIMIT, CREATED, _read_regular


def staged_bom(root, *, expected_package_sha256, created):
    """Bind the inventory to the exact source archive represented by the stage."""
    files = staged_release_files(root, expected_package_sha256=expected_package_sha256)
    return file_inventory_bom(files, expected_package_sha256, created)


def file_inventory_bom(files, expected_package_sha256, created):
    """Render the file inventory verified while reconstructing the pinned archive."""
    if type(created) is not str or CREATED.fullmatch(created) is None:
        raise ValueError("expected a UTC BOM creation timestamp")
    datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
    serial = uuid5(NAMESPACE_URL, "https://github.com/infinri/Writ/staged-bom/1/"
                                  f"{expected_package_sha256}/{created}")
    document = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "timestamp": created,
            "component": {
                "type": "file",
                "bom-ref": "release-package",
                "name": "Writ release archive",
                "hashes": [{"alg": "SHA-256", "content": expected_package_sha256}],
            },
            "properties": [{"name": "writ:release:coverage", "value": "exact-staged-archive-members"}],
        },
        "components": [
            {
                "type": "file",
                "bom-ref": f"member:{name}",
                "name": name,
                "hashes": [{"alg": "SHA-256", "content": digest}],
                "properties": [{"name": "writ:release:member-size", "value": str(size)}],
            }
            for name, (digest, size) in sorted(files.items())
        ],
    }
    return (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-root", required=True, type=Path)
    parser.add_argument("--package-sha256", required=True)
    parser.add_argument("--created", required=True)
    parser.add_argument("--verify", type=Path, metavar="CYCLONEDX_DOCUMENT")
    args = parser.parse_args()
    try:
        expected = staged_bom(args.stage_root, expected_package_sha256=args.package_sha256,
                              created=args.created)
        if args.verify is None:
            sys.stdout.buffer.write(expected)
        elif _read_regular(args.verify, BOM_LIMIT) != expected:
            raise ValueError("CycloneDX document differs from the staged archive")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
