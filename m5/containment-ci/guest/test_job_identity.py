from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from job_identity import COMMAND, job_identity_test, workload_identity


class JobIdentityTest(unittest.TestCase):
    def test_exact_gate_record_and_post_gate_descriptor_set(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            group = root / "writ-job-launcher@instance.service" / "job"
            group.mkdir(parents=True)
            (group / "cgroup.procs").write_text("12\n13\n")
            proc = root / "13"
            (proc / "fd").mkdir(parents=True)
            (proc / "attr").mkdir()
            for number, target in enumerate(("/dev/null", "pipe:[34]", "pipe:[35]")):
                (proc / "fd" / str(number)).symlink_to(target)
            (proc / "stat").write_text("13 (sleep) " + " ".join(["0"] * 20))
            (proc / "status").write_text(
                "NoNewPrivs: 1\nCapEff: 0000\nCapPrm: 0000\n"
                "Uid: 90 90 90 90\nGid: 91 91 91 91\nGroups:\n"
            )
            (proc / "attr/current").write_text("writ-bwrap//&writ-job-child (enforce)\n")
            (proc / "oom_score_adj").write_text("500\n")
            (proc / "limits").write_text(
                "Max open files 64 64 files\nMax file size 1048576 1048576 bytes\n"
                "Max pending signals 64 64 signals\nMax core file size 0 0 bytes\n"
                "Max processes 256 256 processes\nMax msgqueue size 819200 819200 bytes\n"
                "Max locked memory 65536 65536 bytes\n"
            )
            def observed(child_group, command, job_id, handle_scope):
                self.assertEqual(child_group, group)
                self.assertEqual(command, COMMAND)
                if job_id != "example":
                    return {}
                return {"unit": group.parent.name, "workload_pid": 13, "workload_start_ticks": "0",
                        "workload_pidfd": 30, "launcher_pid": 11, "launcher_invocation": "a" * 32,
                        "direct_pid": 12, "live_descriptors": {
                            entry.name: str(entry.readlink()) for entry in (proc / "fd").iterdir()
                        }}

            with (patch("job_identity.PROC", root),
                  patch("job_identity.pwd.getpwnam", return_value=SimpleNamespace(pw_uid=90, pw_gid=91)),
                  patch("job_identity.observe_descriptor_job", side_effect=observed),
                  patch("job_identity.process_exited", return_value=False) as exited):
                self.assertEqual(workload_identity(group, "example", None)["gate_pid"], "13")
                self.assertEqual(workload_identity(group, "example", None)["launcher_invocation"], "a" * 32)
                self.assertEqual(workload_identity(group, "other", None), {})
                exited.return_value = True
                self.assertEqual(workload_identity(group, "example", None), {})
                exited.return_value = False
                label = proc / "attr/current"
                label.write_text("writ-bwrap//&writ-job-child (complain)\n")
                self.assertEqual(workload_identity(group, "example", None), {})
                label.write_text("writ-bwrap//&writ-job-child (enforce)\n")
                limits = proc / "limits"
                valid_limits = limits.read_text()
                limits.write_text(valid_limits.replace("819200 819200", "409600 819200"))
                self.assertEqual(workload_identity(group, "example", None), {})
                limits.write_text(valid_limits)
                (proc / "fd" / "4").symlink_to("pipe:[36]")
                self.assertEqual(workload_identity(group, "example", None), {})

    def test_positive_requires_kill_proof_pidfd_exit_and_workspace_cleanup(self):
        pins = {"hello_launcher_digest": "sha256:reviewed"}
        finished = {"started": "1", "outcome": "finished", "result_exit_status": "0",
                    "result_populated_zero": "true", "result_cgroup_kill_used": "true",
                    "result_reason": "exited", "peer_uid": "0", "hello_build": "release", **pins}
        instance = "writ-job-launcher@example.service"
        binding = {"run_id": "1" * 64}
        with (patch("job_identity.release_launcher_pins", return_value=pins),
              patch("job_identity.collect", side_effect=lambda *args, accept, **options:
                    {"job_unit": instance, "workload_pidfd": 30} if accept(finished) else {}),
              patch("job_identity.process_exited", return_value=True) as exited,
              patch("job_identity.launcher_workspace_gone", return_value=True) as workspace):
            self.assertEqual(job_identity_test(binding)["launcher_result"], finished)
            workspace.assert_called_with(instance)
            self.assertNotIn("workload_pidfd", job_identity_test(binding))
            workspace.return_value = False
            self.assertEqual(job_identity_test(binding), {})
            workspace.return_value = True
            exited.return_value = False
            self.assertEqual(job_identity_test(binding), {})
            exited.return_value = True
            with patch.dict(finished, {"result_cgroup_kill_used": "false"}):
                self.assertEqual(job_identity_test(binding), {})
