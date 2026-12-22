import hashlib
import json
import os
from contextlib import ExitStack, nullcontext
from pathlib import Path
import re
import select
from subprocess import PIPE, CompletedProcess, Popen, run
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from launcher_measure import (
    CGROUP_FILES, NAMESPACES, SERIAL_LOCATIONS, cgroup_sample, collect, descriptor_gate_record, descriptor_test,
    abstract_canary, abstract_listener_exists, completed_release_probe, descriptors_clean, filesystem_test, pid_test, roundtrip,
    first_job_owned, job_serial_control_verified, live_descriptors, namespace_control_test, namespaces_match, network_test,
    process_uid_matches, residue_refusal, serial_endpoint_refusal, serial_queue_isolation, service_pid_test,
    writable_file_mounts,
)


class LauncherMeasurementTest(unittest.TestCase):
    def test_serial_queue_isolation_requires_both_queues_and_independent_views(self):
        first = {"ipc_namespace": "ipc:[11]", "observed_ipc_namespace": "ipc:[11]",
                 "sysv_queue": "create", "posix_queue": "create"}
        successor = {"ipc_namespace": "ipc:[12]", "observed_ipc_namespace": "ipc:[12]",
                     "sysv_queue": "absent", "posix_queue": "absent"}
        self.assertTrue(serial_queue_isolation(first, successor, "ipc:[10]"))
        self.assertFalse(serial_queue_isolation(first, successor, "ipc:[11]"))
        self.assertFalse(serial_queue_isolation(first, successor | {"posix_queue": "denied"}, "ipc:[10]"))
        self.assertFalse(serial_queue_isolation(first, successor | {"observed_ipc_namespace": "ipc:[11]"}, "ipc:[10]"))

    def test_serial_controls_need_all_live_comparisons(self):
        paths = {str(path): True for path in SERIAL_LOCATIONS}
        observations = {"ownership_controls": paths, "jobs_entry_control": True,
                        "lingering_process_control": True, "core_control": True, "key_users_control": True}
        self.assertFalse(job_serial_control_verified(observations))
        paths["/dev/mqueue"] = True
        self.assertTrue(job_serial_control_verified(observations))
        for field in ("jobs_entry_control", "lingering_process_control", "core_control", "key_users_control"):
            self.assertFalse(job_serial_control_verified(dict(observations, **{field: False})))
        paths["/run"] = False
        self.assertFalse(job_serial_control_verified(observations))

    def test_serial_refusal_requires_the_exact_finding_in_the_exact_unit(self):
        result = {"instance": "test", "started": "0", "outcome": "refused:LAUNCH_UNAVAILABLE",
                  "peer_uid": "0", "hello_build": "release"}
        with patch("launcher_measure.subprocess.run") as journal:
            journal.return_value = CompletedProcess([], 0, "writ-job-launcher: residue: [KeyUsers]\n", "")
            self.assertTrue(residue_refusal(result, "KeyUsers"))
            self.assertIn("writ-job-launcher@test.service", journal.call_args.args[0])
            self.assertFalse(residue_refusal(result, "JobProcess(1)"))
            journal.reset_mock()
            self.assertFalse(residue_refusal(dict(result, hello_build="test-faults"), "KeyUsers"))
            journal.assert_not_called()

    def test_second_connection_requires_real_refusal_while_first_group_is_live(self):
        group = Path("/cgroup/job")
        with (patch("launcher_measure.subprocess.run") as peer,
              patch("launcher_measure.populated", return_value=True) as populated):
            peer.return_value = CompletedProcess([], 1, b"", b"transport timeout")
            self.assertEqual(serial_endpoint_refusal(group), {})
            peer.return_value = CompletedProcess([], 0, b"", b"")
            self.assertEqual(serial_endpoint_refusal(group), {"second_connection": "refused"})
            populated.return_value = False
            self.assertEqual(serial_endpoint_refusal(group), {})

    def test_mount_inventory_preserves_escaped_paths_and_excludes_virtual_interfaces(self):
        data = """1 0 8:1 / / rw - ext4 /dev/vda1 rw
2 1 0:1 / /sys rw - sysfs sysfs rw
3 1 0:2 / /run/with\\040space rw - tmpfs tmpfs rw
4 1 0:3 / /rom ro - iso9660 /dev/sr0 ro
"""
        self.assertEqual(writable_file_mounts(data), [Path("/"), Path("/run/with space")])

    def test_job_uid_scan_checks_saved_and_filesystem_uids(self):
        with TemporaryDirectory() as directory:
            status = Path(directory, "status")
            status.write_text("Name:\tfixture\nUid:\t1\t2\t3\t4\n")
            self.assertTrue(process_uid_matches(status.parent, 3))
            self.assertTrue(process_uid_matches(status.parent, 4))
            self.assertFalse(process_uid_matches(status.parent, 5))
            status.write_text("Uid:\t1\t2\t3\tbad\n")
            with self.assertRaisesRegex(ValueError, "identity fields"):
                process_uid_matches(status.parent, 4)

    def test_ownership_probe_observes_actual_local_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            # The same scanner observes a real UID-owned item using a local test identity.
            match = first_job_owned(root, os.geteuid())
            self.assertEqual(match, root)

    def test_network_requires_real_targets_and_private_namespace(self):
        binding = {"run_id": "1" * 64}
        expected = {
            "netns": "net:[43]", "interfaces": "lo,", "routes": "0", "approval": "refused",
            "external": "no-route", "abstract": "absent", "abstract_connect": "refused",
        }
        external = MagicMock()
        external.getsockname.return_value = ("192.0.2.1", 31000)
        pid = os.getpid()
        artifact = Path(__file__)
        with (patch("launcher_measure.protected_executable", return_value=(1, 2)),
              patch("launcher_measure.LAUNCHER_ARTIFACTS", (("hello_launcher_digest", artifact),)),
              patch("launcher_measure.service_pid", return_value=pid) as daemon,
              patch("launcher_measure.approval_endpoint", return_value=True) as endpoint,
              patch("launcher_measure.external_canary", return_value=nullcontext(external)),
              patch("launcher_measure.abstract_canary", return_value=nullcontext(MagicMock())),
              patch("launcher_measure.socket.create_connection") as approval,
              patch("launcher_measure.roundtrip") as live,
              patch("launcher_measure.network_helper_baseline", return_value=True) as baseline,
              patch("launcher_measure.os.readlink", return_value="net:[42]"),
              patch("launcher_measure.completed_release_probe") as launch):
            launch.return_value = dict(expected)
            self.assertTrue(network_test(binding))
            self.assertEqual(launch.call_args.args[3], {
                "hello_launcher_digest": "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest(),
            })
            self.assertEqual(approval.call_count, 2)
            self.assertEqual(live.call_count, 4)
            self.assertEqual(baseline.call_args.args[:2], (31000, "1" * 16))
            run(["/bin/sh", "-n"], input=launch.call_args.args[2], text=True, check=True)
            launch.return_value = dict(expected, netns="net:[42]")
            self.assertFalse(network_test(binding))
            launch.return_value = dict(expected, abstract_connect="reachable")
            self.assertFalse(network_test(binding))
            daemon.side_effect = [pid, pid + 1]
            launch.return_value = dict(expected)
            self.assertFalse(network_test(binding))
            daemon.side_effect = None
            launch.reset_mock()
            baseline.return_value = False
            self.assertFalse(network_test(binding))
            launch.assert_not_called()
            baseline.return_value = True
            endpoint.return_value = False
            self.assertFalse(network_test(binding))
            launch.assert_not_called()

    def test_abstract_canary_exchanges_stream_bytes_and_disappears(self):
        name = "writ-m5a12-test-" + uuid4().hex
        self.assertFalse(abstract_listener_exists(name))
        with abstract_canary(name) as listener:
            self.assertTrue(abstract_listener_exists(name))
            roundtrip(listener, "\0" + name)
            with self.assertRaisesRegex(ValueError, "already exists"):
                with abstract_canary(name):
                    self.fail("fixture replaced a live abstract socket")
        self.assertFalse(abstract_listener_exists(name))

    def test_pid_canary_reaps_its_exact_live_child(self):
        with patch("launcher_measure.completed_release_probe") as observe:
            canary = {}

            def measure(_binding, _label, script, _pins):
                pid = int(re.search(r"kill -0 ([0-9]+)", script)[1])
                canary["proc"] = Path(f"/proc/{pid}")
                canary["start"] = (canary["proc"] / "stat").read_text().rsplit(")", 1)[1].split()[19]
                self.assertTrue((canary["proc"] / "exe").samefile("/usr/bin/sleep"))
                namespace = os.readlink("/proc/self/ns/pid")
                different = "pid:[1]" if namespace != "pid:[1]" else "pid:[2]"
                return {"processes": "2", "signal": "refused", "proc": "absent", "pidns": different}

            observe.side_effect = measure
            self.assertTrue(pid_test({}, {"artifact": "reviewed"}))
            try:
                current = (canary["proc"] / "stat").read_text().rsplit(")", 1)[1].split()[19]
            except FileNotFoundError:
                current = None
            self.assertNotEqual(current, canary["start"])

    def test_pid_trial_requires_release_termination_and_no_exact_workspace(self):
        finished = {"instance": "target", "started": "1", "outcome": "finished", "result_exit_status": "0",
                    "result_reason": "exited", "result_cgroup_kill_used": "true", "result_populated_zero": "true",
                    "peer_uid": "0", "hello_build": "release", "hello_launcher_digest": "sha256:reviewed"}
        pins = {"hello_launcher_digest": "sha256:reviewed"}
        observations = {"signal": "refused", "proc": "absent"}
        with (TemporaryDirectory() as directory,
              patch("launcher_measure.SLICE", Path(directory)),
              patch("launcher_measure.JOBS", Path(directory)),
              patch("launcher_measure.collect",
                    side_effect=lambda *args, accept: observations if accept(finished) else {})):
            self.assertEqual(completed_release_probe({}, "pid", "exit 0", pins), observations)
            for wrong in ({"hello_build": "test-faults"}, {"hello_launcher_digest": "substituted"},
                          {"result_cgroup_kill_used": "false"}, {"instance": "../target"}, {"peer_uid": "1000"}):
                with patch.dict(finished, wrong):
                    self.assertEqual(completed_release_probe({}, "pid", "exit 0", pins), {})
            (Path(directory) / "job-target").mkdir()
            self.assertEqual(completed_release_probe({}, "pid", "exit 0", pins), {})

    def test_filesystem_comparison_requires_exact_canary_and_restoration(self):
        binding = {"run_id": "1" * 64}
        expected = {
            "read_sentinel": "refused", "write_usr": "refused", "write_host": "refused",
            "work": "m5a12-" + binding["run_id"][:16],
        }
        exposed = dict(expected, read_sentinel=expected["work"])
        with (TemporaryDirectory() as directory,
              patch("launcher_measure.tempfile.TemporaryDirectory", return_value=nullcontext(directory)),
              patch("launcher_measure.FS_PATHS", {}),
              patch("launcher_measure.filesystem_control_profile", return_value=nullcontext("control")),
              patch("launcher_measure.collect") as collect_job):
            collect_job.side_effect = [expected, exposed, expected]
            self.assertEqual(filesystem_test(binding), (True, True))
            self.assertEqual(collect_job.call_args_list[1].kwargs["runtime_profile"], "control")
            run(["/bin/sh", "-n"], input=collect_job.call_args_list[0].args[2], text=True, check=True)
            collect_job.side_effect = [expected, expected, expected]
            self.assertEqual(filesystem_test(binding), (True, False))
            collect_job.side_effect = [expected, exposed, exposed]
            self.assertEqual(filesystem_test(binding), (False, False))

    def test_cgroup_permission_observation_cannot_use_a_departed_job(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            unit = root / "launcher"
            group = unit / "job"
            group.mkdir(parents=True)
            for parent in (root, unit, group):
                for name in CGROUP_FILES:
                    (parent / name).touch()
            (unit / "cgroup.subtree_control").write_text("cpu memory pids\n")
            (group / "cgroup.controllers").write_text("cpu memory pids\n")
            for key, value in {"memory.max": "268435456", "pids.max": "64", "cpu.max": "50000 100000"}.items():
                (group / key).write_text(value + "\n")
            with (patch("launcher_measure.SLICE", root),
                  patch("launcher_measure.populated", side_effect=[True, False]),
                  patch("launcher_measure.subprocess.run",
                        return_value=CompletedProcess([], 0, b"", b"")) as attempt):
                self.assertEqual(cgroup_sample(group), {})
                self.assertEqual([call.args[0][2] for call in attempt.call_args_list], ["writ", "writ-agent"])

    def test_reject_missing_and_shared_namespaces_against_real_inventory(self):
        host = {name: os.readlink(f"/proc/self/ns/{name}") for name in NAMESPACES}
        self.assertFalse(namespaces_match(host, host))
        missing = dict(host)
        del missing["pid"]
        self.assertFalse(namespaces_match(host, missing))

    def test_descriptors_must_be_exact_and_observed(self):
        self.assertTrue(descriptors_clean({"0": "/dev/null", "1": "pipe:[1]", "2": "pipe:[2]"}))
        self.assertFalse(descriptors_clean({"0": "/dev/null", "1": "", "2": "pipe:[2]"}))
        self.assertFalse(descriptors_clean({"0": "/dev/null", "1": "pipe:[1]", "2": "pipe:[2]", "3": "/tmp"}))

    def test_descriptor_baseline_requires_real_status_matching_sample_and_no_residue(self):
        binding = {"run_id": "1" * 64}
        artifact = Path(__file__)
        finished = {
            "instance": "5", "started": "1", "outcome": "finished", "result_reason": "exited",
            "result_exit_status": "37", "result_signal": "", "result_cgroup_kill_used": "true",
            "result_populated_zero": "true", "peer_uid": "0", "hello_build": "release",
            "hello_launcher_digest": "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest(),
        }
        links = {"0": "/dev/null", "1": "pipe:[1]", "2": "pipe:[2]"}
        evidence = {"job_id": "descriptors-1111111111111111", "unit": "writ-job-launcher@5.service", "workload_pid": 20,
                    "workload_start_ticks": "55", "live_descriptors": links, "workload_pidfd": 9,
                    "launcher_invocation": "1" * 32, "launcher_pid": 11, "direct_pid": 12}
        with (patch("launcher_measure.protected_executable", return_value=(1, 2)),
              patch("launcher_measure.LAUNCHER_ARTIFACTS", (("hello_launcher_digest", artifact),)),
              patch("launcher_measure.process_exited", return_value=True) as exited,
              patch("launcher_measure.populated", return_value=False),
              patch("launcher_measure.SLICE", artifact.parent),
              patch("launcher_measure.JOBS", artifact.parent),
              patch("launcher_measure.os.path.lexists", return_value=False) as workspace,
              patch("launcher_measure.collect") as collect_job):
            def collect_fixture(_binding, _label, script, *, marker, sample, accept):
                run(["/bin/sh", "-n"], input=script, text=True, check=True)
                self.assertEqual(marker, b"descriptors-1111111111111111\n")
                return links | evidence if accept(finished) else {}

            collect_job.side_effect = collect_fixture
            observed = descriptor_test(binding)
            self.assertEqual(observed["binding"], binding)
            self.assertEqual(observed["job_id"], evidence["job_id"])
            self.assertEqual(observed["live_descriptors"], links)
            self.assertEqual(observed["launcher_result"], finished)
            self.assertNotIn("workload_pidfd", observed)
            evidence["live_descriptors"] = links | {"3": "pipe:[3]"}
            self.assertEqual(descriptor_test(binding), {})
            evidence["live_descriptors"] = links
            evidence["unit"] = "writ-job-launcher@6.service"
            self.assertEqual(descriptor_test(binding), {})
            evidence["unit"] = "writ-job-launcher@5.service"
            exited.return_value = False
            self.assertEqual(descriptor_test(binding), {})
            exited.return_value = True
            workspace.return_value = True
            self.assertEqual(descriptor_test(binding), {})
            workspace.return_value = False
            for field, different in (("result_exit_status", "0"), ("result_signal", "9"), ("hello_build", "test-faults"),
                                     ("result_cgroup_kill_used", "false"), ("result_populated_zero", "false")):
                with patch.dict(finished, {field: different}):
                    self.assertEqual(descriptor_test(binding), {})

    def test_descriptor_gate_requires_exact_workload_unit_and_launcher_journal_metadata(self):
        unit = "writ-job-launcher@5.service"
        job = "descriptors-0123456789abcdef"
        record = {"_UID": "0", "_SYSTEMD_UNIT": unit, "_SYSTEMD_INVOCATION_ID": "1" * 32,
                  "_EXE": "/usr/local/libexec/writ/writ-job-launcher", "_PID": "10",
                  "MESSAGE": f"writ-job-launcher: pre-gate verified: job {job} direct 20 sandbox child 30"}
        raw = json.dumps(record)
        self.assertEqual(descriptor_gate_record(raw, unit, job, 30), {
            "job_id": job, "launcher_invocation": "1" * 32, "launcher_pid": 10, "direct_pid": 20,
        })
        self.assertFalse(descriptor_gate_record(raw, unit, job, 31))
        self.assertFalse(descriptor_gate_record(raw + "\n" + raw, unit, job, 30))
        for key, value in (("_UID", "1"), ("_PID", "30"), ("_SYSTEMD_INVOCATION_ID", ""),
                           ("_EXE", "/tmp/writ-job-launcher"), ("_SYSTEMD_UNIT", "other")):
            self.assertFalse(descriptor_gate_record(json.dumps(record | {key: value}), unit, job, 30))

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "requires Linux pidfds")
    def test_descriptor_observer_detects_real_inherited_synthetic_file(self):
        command = [sys.executable, "-c", "import sys; print('ready', flush=True); sys.stdin.read(1)"]
        expected = b"\0".join(map(os.fsencode, command)) + b"\0"
        group = Path("/cgroup/writ-job-launcher@test.service/job")
        with TemporaryDirectory() as directory, ExitStack() as opened:
            path = Path(directory) / "inert-canary"
            with path.open("wb") as canary:
                canary.write(b"qualification-only\n")
                fd = canary.fileno()
                with Popen(command, stdin=PIPE, stdout=PIPE, pass_fds=(fd,)) as child:
                    try:
                        # Python startup can open and close descriptors. Observe the stable workload.
                        readable, _, _ = select.select([child.stdout], [], [], 5)
                        self.assertTrue(readable, "synthetic workload did not become ready")
                        self.assertEqual(child.stdout.readline(), b"ready\n")
                        with (patch("launcher_measure.child_identities", return_value={child.pid: ("55",)}),
                              patch("launcher_measure.DESCRIPTOR_BUSYBOX", Path(sys.executable))):
                            observed = live_descriptors(group, expected, opened)
                        self.assertEqual(observed["workload_pid"], child.pid)
                        self.assertEqual(observed["live_descriptors"][str(fd)], str(path))
                        self.assertFalse(descriptors_clean(observed["live_descriptors"]))
                    finally:
                        child.terminate()

    def test_namespace_control_requires_reason_specific_refusal_from_exact_copy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            private = root / "private"
            private.write_bytes(b"fixture")
            setting = root / "restriction"
            setting.write_text("1\n")
            case = root / "copy"
            case.mkdir()

            def probe(identifier, option, copy):
                self.assertEqual((identifier, option), ("P-USERNS", "--bwrap"))
                self.assertEqual(copy.read_bytes(), private.read_bytes())
                self.assertEqual(copy.stat().st_mode & 0o7777, 0o755)
                return {"status": "missing", "observations": [
                    ("bwrap", str(copy)), ("bwrap_setuid", "false"),
                    ("job_exit", "1"), ("job_diagnostic", diagnostic),
                ]}

            with (patch("launcher_measure.PRIVATE_BWRAP", private),
                  patch("launcher_measure.APPARMOR_USERNS_SETTING", setting),
                  patch("launcher_measure.tempfile.TemporaryDirectory", return_value=nullcontext(case)),
                  patch("launcher_measure.service_control_probe", side_effect=probe)):
                diagnostic = "bwrap: failed to start shell: Permission denied"
                self.assertFalse(namespace_control_test())
                diagnostic = "bwrap: creating new namespace failed: Operation not permitted"
                self.assertTrue(namespace_control_test())

    def test_job_output_cannot_supply_an_independent_sample(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "writ-job-launcher@canary.service").mkdir()
            output = root / "stdout"
            output.write_text("descendants=observed\n")
            process = MagicMock()
            process.poll.return_value = None
            process.communicate.return_value = ("instance=canary\n", None)
            with (patch("launcher_measure.SLICE", root),
                  patch.object(Path, "glob", side_effect=[[], list(root.glob("*.service")),
                                                         [], list(root.glob("*.service"))]),
                  patch("launcher_measure.job", side_effect=lambda *a, **k: nullcontext(([], output))),
                  patch("launcher_measure.subprocess.Popen", side_effect=lambda *a, **k: nullcontext(process)),
                  patch("launcher_measure.populated", return_value=True),
                  patch("launcher_measure.job_canary", return_value=True)):
                args = ({}, "canary", "")
                self.assertEqual(collect(*args, marker=b"canary", sample=lambda group: {},
                                         accept=bool), {})
                with self.assertRaisesRegex(ValueError, "overlaps independent observations"):
                    collect(*args, marker=b"canary", sample=lambda group: {"descendants": "observed"},
                            accept=bool)

    def test_service_pid_must_remain_bound_across_measurement(self):
        pid = os.getpid()
        with (patch("launcher_measure.os.pidfd_open", return_value=os.open("/dev/null", os.O_RDONLY)),
              patch("launcher_measure.select.poll") as poll,
              patch("launcher_measure.service_pid", side_effect=[pid, pid, pid + 1]),
              patch("launcher_measure.release_launcher_pins", return_value={"artifact": "reviewed"}),
              patch("launcher_measure.pid_test", return_value=True),
              patch("launcher_measure.completed_release_probe", return_value={"signal": "refused", "proc": "absent"})):
            poll.return_value.poll.return_value = []
            self.assertFalse(service_pid_test({}))
