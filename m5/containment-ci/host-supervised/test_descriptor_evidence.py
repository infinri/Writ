import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from measurement_fixture import measured_fixture
from trial_measurement import KEY_ARTIFACT
import copy
import unittest

from fault_observations import validate_ordinary_comparison
from descriptor_evidence import descriptor_control_verified, descriptor_positive_verified
from gate_evidence import DIGESTS, MANIFEST, REF, REPO


def fd_trial(binding, artifacts, *, inherited=False, fault=False):
    """Construct a synthetic retained report, without touching a process or filesystem."""
    prefix = "faults/" if fault else ""
    invocation = ("1" if inherited else "2") * 32
    name = "fd-inheritance" if inherited else "descriptors"
    job = f"{name}-{binding['run_id'][:16]}"
    launcher = "sha256:" + artifacts[prefix + "writ-job-launcher"]
    helper = "sha256:" + artifacts[prefix + "writ-cgroup-exec"]
    digest = "sha256:" + "a" * 64
    fds = {"0": "/dev/null", "1": "pipe:[40]", "2": "pipe:[41]"}
    if inherited:
        fds["9"] = "/work/descriptor-canary"
    identity = {
        "job_id": job, "launcher_invocation": invocation, "unit": "writ-job-launcher@test.service",
        "workload_pid": 30, "workload_start_ticks": "52", "launcher_pid": 10,
    }
    record = identity | {
        "binding": binding.copy(), "direct_pid": 20, "live_descriptors": fds.copy(), "descriptor_report": fds.copy(),
        "workload_exited": True, "unit_unpopulated": True, "workspace_removed": True,
        "launcher_result": {"started": "1", "instance": "test", "peer_uid": "0", "outcome": "finished",
                            "result_reason": "exited", "result_exit_status": "99" if fault and not inherited else "37",
                            "result_signal": "", "result_cgroup_kill_used": "true", "result_populated_zero": "true",
                            "result_request_digest": digest, "hello_build": "test-faults" if fault else "release",
                            "hello_exec_digest": helper, "hello_launcher_digest": launcher},
    }
    if inherited:
        record["inherited_canary"] = {"descriptor": 9, "device": 66, "inode": 92}
        record["spawn_descriptor"] = record["inherited_canary"] | {
            "direct_pid": 20, "launcher_invocation": invocation, "job_id": job, "phase": "launcher-spawn",
        }
    else:
        finished = {
            "contract": "writ-launch-result/1", "job_id": job, "request_digest": digest, "reason": "exited",
            "exit_status": 37, "signal": None, "kill": {"used": True, "populated_zero": True}, "cpu_usage_usec": 3,
            "output_bytes": {"stdout": 4, "stderr": 0}, "memory_events": {"max": 0, "oom": 0, "oom_kill": 0},
            "pids_events": {"max": 0}, "digests": dict.fromkeys(
                ("bwrap", "bwrap_profile", "apparmor_profile", "runtime_profile"), digest) | {"exec": helper},
        }
        record["status_comparison"] = identity | {
            "started_ns": 10, "observed_status_ns": 11, "finished_ns": 12, "observed_status_exit": 99,
            "status_pipe": "pipe:[302]", "observed_write_pipe": "pipe:[302]", "bytes_written": 21,
            "workload_wait_status": 37 << 8, "independent_finished": finished,
            "reported_finished": copy.deepcopy(finished),
        }
        if fault:
            record["status_comparison"]["reported_finished"]["exit_status"] = 99
    return record


def fd_control(parent, child, artifacts):
    return {"parent_binding": parent, "child_binding": child,
            "inherited": fd_trial(child, artifacts, inherited=True, fault=True),
            "status_trial": fd_trial(child, artifacts, fault=True)}


class DescriptorEvidenceTests(unittest.TestCase):
    def setUp(self):
        facts = {key: "a" * length for key, length in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=321, manifest_sha256=MANIFEST)
        self.parent = facts | {"run_id": "1" * 64, "issued": 100, "expires": 400}
        self.child = self.parent | {"run_id": "2" * 64, "image_sha256": "b" * 64}
        self.artifacts = dict(zip(("writ-job-launcher", "writ-cgroup-exec", "faults/writ-job-launcher",
                                   "faults/writ-cgroup-exec"), [char * 64 for char in "cdef"]))

    def test_ordinary_reports_require_same_started_instance_and_independent_complete_result(self):
        ordinary = fd_trial(self.parent, self.artifacts)
        verify = lambda record: descriptor_positive_verified(record, self.parent, self.artifacts)
        self.assertTrue(verify(ordinary))
        self.assertFalse(verify({k: v for k, v in ordinary.items() if k != "status_comparison"}))
        for field, value in (("launcher_invocation", "a"*32), ("workload_pid", 31), ("observed_status_ns", 10),
                             ("workload_wait_status", 0), ("observed_write_pipe", "pipe:[45]"), ("bytes_written", False)):
            with self.subTest(field=field):
                self.assertFalse(verify(ordinary | {"status_comparison": ordinary["status_comparison"] | {field: value}}))
        for field, value in (("cpu_usage_usec", 4), ("exit_status", 99), ("pids_events", {"max": False}),
                             ("digests", {}), ("kill", {"used": 1, "populated_zero": True})):
            changed = copy.deepcopy(ordinary)
            changed["status_comparison"]["reported_finished"][field] = value
            self.assertFalse(verify(changed))
        self.assertFalse(verify(ordinary | {"workspace_removed": 1}))
        self.assertFalse(verify(ordinary | {"live_descriptors": ordinary["live_descriptors"] | {"9": "/fixture"}}))

    def test_ordinary_credit_requires_the_authenticated_matching_control(self):
        ordinary = fd_trial(self.parent, self.artifacts)
        control = fd_control(self.parent, self.child, self.artifacts)
        with TemporaryDirectory() as directory:
            def sign(case, trial):
                return measured_fixture(Path(directory), self.parent, self.child, case, trial)
            envelope = sign("P-FD-CONTROL", control)
            pins = self.artifacts | {KEY_ARTIFACT: hashlib.sha256(envelope["public_key"].encode()).hexdigest()}
            report = {"parent_binding": self.parent, "child_binding": self.child,
                      "artifacts": pins, "observations": {"P-FD-CONTROL": envelope}}
            status = ordinary.pop("status_comparison")
            paired = {"primary": ordinary, "measurement": sign("P-FD-POSITIVE", status)}
            validate_ordinary_comparison("P-FD-POSITIVE", paired, self.parent, report)
            with self.assertRaisesRegex(ValueError, "paired descriptor control"):
                validate_ordinary_comparison("P-FD-POSITIVE", paired, self.parent, report | {"observations": {}})
            paired["measurement"] = sign("P-FD-POSITIVE", status | {"observed_status_exit": 93})
            with self.assertRaisesRegex(ValueError, "different status inputs"):
                validate_ordinary_comparison("P-FD-POSITIVE", paired, self.parent, report)

    def test_child_requires_distinct_artifacts_and_both_independently_bound_observations(self):
        control = fd_control(self.parent, self.child, self.artifacts)
        verify = lambda record: descriptor_control_verified(record, self.parent, self.child, self.artifacts)
        self.assertTrue(verify(control))
        self.assertFalse(verify(control | {"status_trial": control["inherited"]}))
        self.assertFalse(verify(control | {"child_binding": self.parent}))
        self.assertFalse(verify(control | {"inherited": control["inherited"] | {"spawn_descriptor": {}}}))
        for key, value in (("descriptor", True), ("device", 77), ("inode", 91), ("phase", "after-workload-exec")):
            inherited = control["inherited"]
            self.assertFalse(verify(control | {"inherited": inherited | {
                "spawn_descriptor": inherited["spawn_descriptor"] | {key: value}}}))
        trial = control["status_trial"]
        for record in (trial | {"binding": self.parent}, trial | {"unit_unpopulated": False},
                       trial | {"launcher_result": trial["launcher_result"] | {"hello_build": "release"}},
                       trial | {"status_comparison": trial["status_comparison"] | {"observed_status_exit": 98}}):
            self.assertFalse(verify(control | {"status_trial": record}))
        same_launcher = self.artifacts | {"faults/writ-job-launcher": self.artifacts["writ-job-launcher"]}
        self.assertFalse(descriptor_control_verified(control, self.parent, self.child, same_launcher))
