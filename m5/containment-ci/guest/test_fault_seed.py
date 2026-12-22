import hashlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fault_seed
from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode


class FaultSeedTest(unittest.TestCase):
    def setUp(self):
        facts = {name: "a" * width for name, width in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=321, manifest_sha256=MANIFEST)
        self.parent = facts | {"run_id": "b" * 64, "issued": 100, "expires": 400}
        self.child = self.parent | {"run_id": "c" * 64, "issued": 101, "expires": 401, "image_sha256": "d" * 64}
        self.rows = {"P-NET-CONTROL": {"exit_code": 0, "outcome": "pass"}}
        self.report = {"contract": fault_seed.MEASURED_CONTRACT, "parent_binding": self.parent,
                       "child_binding": self.child, "artifacts": {"fault-launcher": "e" * 64},
                       "results": self.rows, "observations": {"P-NET-CONTROL": {"fixture": True}}}
        self.raw = encode(self.report)

    def test_exact_parent_receives_only_approved_control_rows_and_raw_digest(self):
        report, digest = fault_seed.validate_fault_seed(self.raw, self.parent)
        self.assertEqual(report, self.report)
        self.assertEqual(digest, hashlib.sha256(self.raw).hexdigest())
        with self.assertRaisesRegex(ValueError, "admitted attempt"):
            fault_seed.validate_fault_seed(self.raw, self.parent | {"run_id": "3" * 64})
        with self.assertRaisesRegex(ValueError, "canonical"):
            fault_seed.validate_fault_seed(b" " + self.raw, self.parent)

    def test_rejects_observation_free_and_mismatched_reports(self):
        legacy = self.report | {"contract": "writ-m5a12-fault-report/1"}
        del legacy["observations"]
        with self.assertRaisesRegex(ValueError, "canonical"):
            fault_seed.validate_fault_seed(encode(legacy), self.parent)
        for observations in ({}, {"P-NET-CONTROL": {}}, {"P-PID-CONTROL": {"fixture": True}}):
            with self.subTest(observations=observations), self.assertRaisesRegex(ValueError, "observations"):
                fault_seed.validate_fault_seed(encode(self.report | {"observations": observations}), self.parent)

    def test_rejects_child_replay_wrong_source_and_wrong_image_role(self):
        for changes in ({"run_id": self.parent["run_id"]},
                        {"image_sha256": self.parent["image_sha256"]},
                        {"source_sha": "1" * 40}, {"control_sha": "2" * 40}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "separate image"):
                fault_seed.validate_fault_seed(encode(self.report | {"child_binding": self.child | changes}),
                                               self.parent)

    def test_rejects_bad_artifact_results_and_unassigned_rows(self):
        for artifacts in ({}, {"fault-launcher": "z" * 64}, {"fault-launcher": False}):
            with self.subTest(artifacts=artifacts), self.assertRaisesRegex(ValueError, "artifact digests"):
                fault_seed.validate_fault_seed(encode(self.report | {"artifacts": artifacts}), self.parent)
        for rows in ({}, {"P-FD-POSITIVE": fault_seed.PASS}, {"BROKER-CRASH": fault_seed.PASS},
                     {"P-NET-CONTROL": {"exit_code": False, "outcome": "pass"}},
                     {"P-NET-CONTROL": {"exit_code": 1, "outcome": "failed"}}):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "unapproved or unsuccessful"):
                fault_seed.validate_fault_seed(encode(self.report | {"results": rows}), self.parent)

    def test_requires_exact_read_only_iso_mount(self):
        target = Path("/run/writ-ci-seed")
        mount = "10 9 0:13 / /run/writ-ci-seed ro,nosuid,nodev,noexec - iso9660 /dev/sr0 ro"
        with (patch.object(fault_seed, "mount_id", return_value="10"),
              patch.object(fault_seed.os, "fstatvfs", return_value=SimpleNamespace(f_flag=os.ST_RDONLY)) as statvfs,
              patch.object(Path, "read_text", return_value=mount) as proc):
            self.assertEqual(fault_seed.verify_seed_mount(target, 1), "10")
            for wrong in (mount.replace("iso9660", "ext4"), mount.replace("/run/writ-ci-seed", "/run"),
                          mount.replace("ro,nosuid,nodev,noexec", "ro"), mount.replace("10 9", "11 9")):
                proc.return_value = wrong
                with self.assertRaisesRegex(ValueError, "exact read-only ISO"):
                    fault_seed.verify_seed_mount(target, 1)
            proc.return_value = mount
            statvfs.return_value = SimpleNamespace(f_flag=0)
            with self.assertRaisesRegex(ValueError, "read-only seed filesystem"):
                fault_seed.verify_seed_mount(target, 1)

    def test_mount_check_and_nofollow_are_required_even_for_optional_input(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            with patch.object(fault_seed, "verify_seed_mount", side_effect=ValueError("not the expected seed")):
                with self.assertRaisesRegex(ValueError, "expected seed"):
                    fault_seed.load_fault_seed(directory, self.parent)
            with patch.object(fault_seed, "verify_seed_mount", return_value="10"):
                self.assertEqual(fault_seed.load_fault_seed(directory, self.parent), (None, None))
                target = directory / "other-report.json"
                target.write_bytes(self.raw)
                (directory / fault_seed.REPORT_NAME).symlink_to(target)
                with self.assertRaises(OSError):
                    fault_seed.load_fault_seed(directory, self.parent)

    def test_report_file_must_share_exact_read_only_mount_and_access_policy(self):
        original_stat = os.fstat

        def root_owned(descriptor):
            info = original_stat(descriptor)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_nlink=info.st_nlink, st_size=info.st_size)

        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            target = directory / fault_seed.REPORT_NAME
            target.write_bytes(self.raw)
            target.chmod(0o600)
            with (patch.object(fault_seed, "verify_seed_mount", return_value="10"),
                  patch.object(fault_seed, "mount_id", return_value="10") as mount,
                  patch.object(fault_seed.os, "fstatvfs", return_value=SimpleNamespace(f_flag=os.ST_RDONLY)),
                  patch.object(fault_seed.os, "fstat", side_effect=root_owned)):
                self.assertEqual(fault_seed.load_fault_seed(directory, self.parent)[0], self.report)
                mount.return_value = "11"
                with self.assertRaisesRegex(ValueError, "bounded file"):
                    fault_seed.load_fault_seed(directory, self.parent)
                mount.return_value = "10"
                target.chmod(0o666)
                with self.assertRaisesRegex(ValueError, "bounded file"):
                    fault_seed.load_fault_seed(directory, self.parent)
                target.chmod(0o600)
                target.write_bytes(b"x" * (fault_seed.LIMIT + 1))
                with self.assertRaisesRegex(ValueError, "bounded file"):
                    fault_seed.load_fault_seed(directory, self.parent)


if __name__ == "__main__":
    unittest.main()
