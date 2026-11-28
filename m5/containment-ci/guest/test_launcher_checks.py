import json
from pathlib import Path
import tempfile
import unittest

from launcher_checks import job_canary, populated, report, root_peer_evidence, successful


class LauncherChecksTest(unittest.TestCase):
    def test_root_peer_refusal_requires_one_trusted_invocation(self):
        event = {
            "MESSAGE": "writ-job-launcher: peer uid 0 refused",
            "_SYSTEMD_UNIT": "writ-job-launcher@exact.service",
            "_SYSTEMD_CGROUP": "/writ.slice/writ-jobs.slice/writ-job-launcher@exact.service",
            "_SYSTEMD_INVOCATION_ID": "a" * 32,
            "_PID": "123",
            "_UID": "0",
            "_EXE": "/usr/local/libexec/writ/writ-job-launcher",
        }
        self.assertEqual(root_peer_evidence(json.dumps(event))["root_peer"], "refused_before_read")
        for replacements in (
            {"_SYSTEMD_UNIT": "different.service"}, {"_SYSTEMD_INVOCATION_ID": ""},
            {"_SYSTEMD_CGROUP": "/system.slice/writ-job-launcher@exact.service"},
            {"_UID": "65534"}, {"_EXE": "/tmp/writ-job-launcher"},
            {"MESSAGE": "writ-job-launcher: peer uid 65534 refused"},
        ):
            self.assertEqual(root_peer_evidence(json.dumps(event | replacements)), {})
        self.assertEqual(root_peer_evidence("\n".join([json.dumps(event)] * 2)), {})

    def test_requires_started_clean_result_and_cgroup_proof(self):
        output = "started=1\noutcome=finished\nresult_exit_status=0\n"
        self.assertFalse(successful(report(output)))
        self.assertTrue(successful(report(output + "result_populated_zero=true\n")))
        with self.assertRaises(ValueError):
            report(output + "started=0\n")

    def test_canary_reader_uses_only_regular_exact_files(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            work = workspace / "work"
            work.mkdir(parents=True)
            target = work / "m5a12-live"
            other = Path(temp) / "canary"
            other.write_bytes(b"dummy\n")
            target.symlink_to(other)
            self.assertFalse(job_canary(workspace, b"dummy\n"))
            target.unlink()
            target.write_bytes(b"dummy\n")
            self.assertTrue(job_canary(workspace, b"dummy\n"))
            self.assertFalse(job_canary(workspace, b"other\n"))

    def test_read_real_cgroup_v2_inventory_if_present(self):
        group = Path("/sys/fs/cgroup")
        if not (group / "cgroup.events").is_file():
            self.skipTest("no exposed cgroup v2 root events")
        self.assertIsInstance(populated(group), bool)
