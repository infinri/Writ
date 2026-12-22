import json
import unittest

from job_identity_control import FAULT_LAUNCHER, GATE_EOF, failed_start, refusal_evidence


class IdentityControlTest(unittest.TestCase):
    name = "identity-gate-eof-0123456789abcdef"
    unit = "writ-job-launcher@3.service"

    def record(self, message, **changes):
        return json.dumps({"_EXE": str(FAULT_LAUNCHER), "_UID": "0", "_SYSTEMD_UNIT": self.unit,
                           "_SYSTEMD_INVOCATION_ID": "a" * 32, "_PID": "42",
                           "MESSAGE": "writ-job-launcher: " + message} | changes)

    def refusal(self, reason):
        return self.record(f"qualification pre-gate refused: job {self.name} "
                           f"direct 69 sandbox child 70 reason {reason}")

    def test_requires_exact_refusal_and_ordered_gate_eof(self):
        refusal = self.refusal("qualification injected verification refusal")
        closed = f"qualification gate closed early: job {self.name}"
        evidence = lambda *records: refusal_evidence(
            "\n".join(records), self.unit, self.name, GATE_EOF, source_gid=25,
        )
        self.assertEqual(evidence(refusal, self.record(closed))["child_pid"], 70)
        self.assertFalse(evidence(refusal, self.record(closed, _PID="43")))
        self.assertFalse(evidence(refusal, self.record(closed, _SYSTEMD_INVOCATION_ID="b" * 32)))
        self.assertFalse(evidence(refusal, self.record(closed, _EXE="/usr/local/bin/wrong")))
        self.assertFalse(evidence(refusal, self.record(closed), self.record(closed)))
        self.assertFalse(evidence(self.record(closed), refusal))
        self.assertFalse(evidence(refusal, self.record(closed),
                                  self.record(f"pre-gate verified: job {self.name} direct 69 sandbox child 70")))

    def test_skip_requires_measured_nonempty_group_on_exact_instance(self):
        evidence = lambda reason: refusal_evidence(
            self.refusal(reason), self.unit, self.name, "skip-setgroups", source_gid=25,
        )
        self.assertEqual(evidence("pid 69: supplementary groups [25]")["direct_pid"], 69)
        self.assertFalse(evidence("pid 70: supplementary groups []"))
        self.assertFalse(evidence("pid 71: supplementary groups [25]"))
        self.assertFalse(evidence("pid 69: supplementary groups [0]"))
        self.assertFalse(evidence("2 processes in the job cgroup, expected 7"))

    def test_failure_cannot_look_like_early_success_or_wrong_artifact(self):
        pins = {"hello_launcher_digest": "sha256:" + "a" * 64, "hello_exec_digest": "sha256:" + "b" * 64}
        result = dict(connected="1", hello="1", peer_uid="0", hello_build="test-faults", started="0",
                      outcome="finished", result_reason="start_failed", result_cgroup_kill_used="true",
                      result_populated_zero="true", **pins)
        self.assertTrue(failed_start(result, pins))
        self.assertFalse(failed_start(result | {"started": "1"}, pins))
        self.assertFalse(failed_start(result | {"outcome": "closed"}, pins))
        self.assertFalse(failed_start(result | {"result_populated_zero": "false"}, pins))
        self.assertFalse(failed_start(result | {"hello_launcher_digest": pins["hello_exec_digest"]}, pins))
