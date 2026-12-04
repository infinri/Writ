from contextlib import redirect_stdout
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from reference_observe import (
    observed, optional_control, probe_rows, runtime_control, service_checks_pass, service_kernel_evidence,
    tmpfs_controls,
)


class ReferenceMeasurementTests(unittest.TestCase):
    def test_measurement_requires_exact_uid_time_and_unique_rows(self):
        now = int(time.time())
        row = {"id": "P-AGENT-DENY", "status": "ok", "observations": {"agent_uid": "1001"},
               "negative_control": {"kind": "vm_trial", "result": "not_run"}}
        report = {"contract": "writ-readiness/1", "uid": 994, "observed_at": now, "probes": [row]}
        self.assertEqual(probe_rows((report, 994, now), 994), {"P-AGENT-DENY": row})
        with self.assertRaisesRegex(ValueError, "identity or time"):
            probe_rows((report, 995, now), 994)
        report["probes"].append(row)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            probe_rows((report, 994, now), 994)

    def test_a_missing_measurement_or_inert_control_does_not_count(self):
        self.assertEqual(observed({}, "P-RENAME", "missing"), {})
        row = {"status": "missing", "observations": []}
        self.assertEqual(observed({"P-RENAME": row}, "P-RENAME", "missing"), {})
        self.assertFalse(runtime_control({
            "negative_control": {"kind": "vm_trial", "result": "failed_as_expected"},
        }))

    def test_tmpfs_controls_require_the_expected_failed_filesystem_classification(self):
        facts = "tmpfs (0x1021994) device unknown journal None uuid unobserved"
        rows = {
            "P-RENAME": {"status": "missing", "observations": {
                "test_root_fs": facts, "same_device_as_target_root": "Some(true)",
            }, "reason": "test root filesystem is not on the allow-list (ext4 with journal or xfs)"},
            "P-FS-TYPE": {"status": "missing", "observations": {"state_root": facts, "target_root": facts},
                          "reason": ("state_root: tmpfs (0x1021994) is not on the allow-list; "
                                     "target_root: tmpfs (0x1021994) is not on the allow-list")},
        }
        self.assertEqual(tmpfs_controls(rows), {"P-RENAME": True, "P-FS-TYPE": True})
        rows["P-RENAME"]["observations"]["same_device_as_target_root"] = "Some(false)"
        rows["P-FS-TYPE"]["observations"]["target_root"] = "unobserved: missing tmpfs fixture"
        self.assertEqual(tmpfs_controls(rows), {"P-RENAME": False, "P-FS-TYPE": False})

    def test_control_availability_isolated_but_rollback_failure_fatal(self):
        output = io.StringIO()
        with redirect_stdout(output), optional_control("P-HARDLINK"):
            raise OSError("detail stays out of evidence")
        self.assertEqual(output.getvalue(), "P-HARDLINK control unavailable (OSError)\n")
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with optional_control("P-HARDLINK"):
                raise RuntimeError("rollback failed")


    def test_private_service_probe_requires_all_paths_and_actual_denial(self):
        measured = {
            "host:/tmp": "absent", "host:/dev/shm": "absent",
            "service:/tmp": "denied", "service:/dev/shm": "denied",
            "credentials": "expected", "ptrace": "denied",
            "config-write": "denied", "unit-write": "denied", "journal": "denied",
            "core-storage": "denied",
            "polkit:stop": "denied", "polkit:restart": "denied", "polkit:reload": "denied",
            "polkit:unit-files": "denied", "polkit:manager-reload": "denied",
        }
        self.assertTrue(service_checks_pass(measured))
        self.assertFalse(service_checks_pass(dict(measured, **{"host:/dev/shm": "readable"})))
        self.assertFalse(service_checks_pass(dict(measured, **{"polkit:reload": "unverified"})))
        self.assertFalse(service_checks_pass(dict(measured, credentials="unexpected")))
        self.assertFalse(service_checks_pass(dict(measured, journal="readable")))
        self.assertFalse(service_checks_pass(dict(measured, **{"core-storage": "unverified"})))
        self.assertFalse(service_checks_pass(dict(measured, **{"config-write": "allowed"})))
        del measured["service:/tmp"]
        self.assertFalse(service_checks_pass(measured))

    def test_service_kernel_requires_own_abstract_socket_absence_and_no_pipe_core(self):
        with TemporaryDirectory() as directory:
            process = Path(directory)
            (process / "net").mkdir()
            (process / "fd").mkdir()
            (process / "fd/3").symlink_to("socket:[10]")
            (process / "limits").write_text("Max core file size       0      0     bytes     \n")
            table = process / "net/unix"
            header = "Num RefCount Protocol Flags Type St Inode Path\n"
            table.write_text(header + "1 2 0 0 1 1 100 @other\n")
            original = Path.read_text
            settings = {"/proc/sys/kernel/core_pattern": "core\n", "/proc/sys/fs/suid_dumpable": "2\n"}

            def read(path):
                return settings[str(path)] if str(path) in settings else original(path)

            with patch.object(Path, "read_text", autospec=True, side_effect=read):
                self.assertEqual(service_kernel_evidence(process)["service_abstract_endpoints"], [])
                table.write_text(header + "1 2 0 0 1 1 10 @service\n")
                with self.assertRaisesRegex(ValueError, "abstract Unix endpoints"):
                    service_kernel_evidence(process)
                settings["/proc/sys/kernel/core_pattern"] = "|/usr/bin/false\n"
                with self.assertRaisesRegex(ValueError, "core policy"):
                    service_kernel_evidence(process)


if __name__ == "__main__":
    unittest.main()
