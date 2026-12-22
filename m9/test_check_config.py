"""Acceptance checks for the redacted offline config command."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from check_config import CONTRACT
from operations_fixture import CONFIG_CONTRACT, MAX_CONFIG_BYTES


COMMAND = Path(__file__).with_name("check_config.py")


class CheckConfigTests(unittest.TestCase):
    def invoke(self, path, *, status, diagnostic=None):
        result = subprocess.run([sys.executable, "-B", str(COMMAND), str(path)], timeout=5,
                                check=False, capture_output=True)
        self.assertEqual(result.returncode, 0 if status == "verified" else 1)
        self.assertEqual(json.loads(result.stdout),
                         {"contract": CONTRACT, "status": status, "diagnostic": diagnostic})
        self.assertEqual(result.stderr, b"")

    def test_verified_config_projects_no_paths_or_values(self):
        with TemporaryDirectory() as directory:
            config = Path(directory) / "private-source.json"
            config.write_text(json.dumps({"contract": CONFIG_CONTRACT, "store_directory": "private-store",
                                          "backup_directory": "private-backup", "backup_keep": 7}))
            self.invoke(config, status="verified")

    def test_invalid_and_oversize_config_return_stable_diagnostics(self):
        with TemporaryDirectory() as directory:
            config = Path(directory) / "private-source.json"
            config.write_bytes(b'{"sensitive-value": 1, "sensitive-value": 2}')
            self.invoke(config, status="unavailable", diagnostic="duplicate-config-field")
            config.write_bytes(b"x" * (MAX_CONFIG_BYTES + 1))
            self.invoke(config, status="unavailable", diagnostic="invalid-config-size")

    def test_nonregular_missing_and_symlink_do_not_leak_input(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.invoke(root, status="unavailable", diagnostic="config-not-regular-file")
            self.invoke(root / "missing", status="unavailable", diagnostic="config-unreadable")
            fifo = root / "fifo"
            os.mkfifo(fifo)
            self.invoke(fifo, status="unavailable", diagnostic="config-not-regular-file")
            link = root / "link"
            link.symlink_to(fifo)
            self.invoke(link, status="unavailable", diagnostic="config-unreadable")
