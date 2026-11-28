from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop_enrollment import publish_enrollment, receipt_record, validate_receipt
from gate_evidence import encode


class DesktopEnrollmentTest(unittest.TestCase):
    def setUp(self):
        self.helper = "e" * 64
        self.context = {
            "binding": {"run_id": "1" * 64, "source_sha": "2" * 40},
            "boot_id": "00000000-0000-0000-0000-000000000001",
            "browser": {"revision": "13", "manifest_sha256": "3" * 64},
            "device_designation_sha256": "4" * 64, "service_config_sha256": "5" * 64,
            "ledger_device": 10, "ledger_inode": 20,
        }
        self.record = encode(receipt_record(self.context, self.helper))

    def test_rejects_replayed_or_substituted_context(self):
        self.assertEqual(validate_receipt(self.record, self.context), self.helper)
        for key, changed in (
            ("boot_id", "00000000-0000-0000-0000-000000000002"),
            ("device_designation_sha256", "6" * 64), ("service_config_sha256", "7" * 64),
            ("ledger_device", 11), ("ledger_inode", 21),
        ):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "stale"):
                    validate_receipt(self.record, self.context | {key: changed})
        for group, key, value in (("binding", "run_id", "8" * 64), ("binding", "source_sha", "9" * 40),
                                  ("browser", "revision", "14")):
            replacement = deepcopy(self.context)
            replacement[group][key] = value
            with self.assertRaisesRegex(ValueError, "stale"):
                validate_receipt(self.record, replacement)
        with self.assertRaisesRegex(ValueError, "stale"):
            validate_receipt(self.record.rstrip(), self.context)

    def test_enrollment_is_private_and_exclusive(self):
        with TemporaryDirectory() as directory:
            receipt = Path(directory) / "enrollment.json"
            with patch("desktop_enrollment.RECEIPT", receipt):
                publish_enrollment(self.context, self.helper)
                self.assertEqual(receipt.read_bytes(), self.record)
                self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(FileExistsError):
                    publish_enrollment(self.context, "f" * 64)
                self.assertEqual(receipt.read_bytes(), self.record)
