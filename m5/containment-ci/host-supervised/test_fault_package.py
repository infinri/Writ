import hashlib
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fault_evidence import PACKAGE_FILES
from fault_package import load_package, private_record, verify_fault_claims
from gate_evidence import DIGESTS, MANIFEST, REF, REPO


class FaultPackageTests(unittest.TestCase):
    case = "P-NET-CONTROL"
    rows = {case: {"outcome": "pass", "exit_code": 0}}
    raw = b"verified report"
    provenance = {"report_sha256": hashlib.sha256(raw).hexdigest(), "cases": [case]}

    def test_claims_require_exact_rows_and_exact_provenance(self):
        result = {"results": self.rows}
        measurement = {"reference": {"fault_guest": self.provenance}}
        verify_fault_claims(result, measurement, self.raw, self.rows)
        for payload, observed, raw, rows in (
            (result, measurement, None, {}),
            ({"results": {self.case: {"outcome": "pass", "exit_code": False}}},
             measurement, self.raw, self.rows),
            (result, {"reference": {}}, self.raw, self.rows),
            ({"results": {}}, measurement, self.raw, self.rows),
            (result, measurement, self.raw + b" ", self.rows),
            ({"results": {**self.rows, "P-FD-CONTROL": self.rows[self.case]}},
             measurement, self.raw, self.rows),
        ):
            with self.assertRaisesRegex(ValueError, "independently verified"):
                verify_fault_claims(payload, observed, raw, rows)
        verify_fault_claims({"results": {}}, {"reference": {}}, None, {})

    def test_inexact_package_fails_before_signature_verification(self):
        facts = {key: "a" * length for key, length in DIGESTS.items()}
        parent = facts | {"manifest_sha256": MANIFEST, "repo": REPO, "ref": REF, "pr": 1,
                          "run_id": "b" * 64, "issued": 100, "expires": 400}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(load_package(root / "absent", root, parent), (None, {}))
            package = root / parent["run_id"]
            package.mkdir()
            with (patch("fault_package.private_directory"),
                  patch("fault_package.verify_authorized_fault_report") as verify):
                with self.assertRaisesRegex(ValueError, "missing or unexpected files"):
                    load_package(root, root, parent)
                for name in (*PACKAGE_FILES, "extra"):
                    (package / name).touch()
                with self.assertRaisesRegex(ValueError, "missing or unexpected files"):
                    load_package(root, root, parent)
                verify.assert_not_called()

    def test_private_record_rejects_changes_during_read(self):
        initial = {
            "st_uid": 0, "st_mode": stat.S_IFREG | 0o600, "st_nlink": 1, "st_size": 4,
            "st_mtime_ns": 1, "st_ctime_ns": 1,
        }
        with TemporaryDirectory() as directory:
            record = Path(directory) / "report"
            record.write_bytes(b"data")
            with patch("fault_package.os.fstat", return_value=SimpleNamespace(**initial)):
                self.assertEqual(private_record(record), b"data")
            for changed in ({"st_size": 5}, {"st_mtime_ns": 2}, {"st_ctime_ns": 2}):
                with (self.subTest(changed=changed),
                      patch("fault_package.os.fstat", side_effect=[
                          SimpleNamespace(**initial), SimpleNamespace(**(initial | changed)),
                      ]),
                      self.assertRaisesRegex(ValueError, "changed during read")):
                    private_record(record)
