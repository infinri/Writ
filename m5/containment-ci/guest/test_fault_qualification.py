import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import fault_qualification as fault
import launcher_admission_control as control
from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode


class FaultQualificationTest(unittest.TestCase):
    def setUp(self):
        facts = {key: "a" * width for key, width in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=321, manifest_sha256=MANIFEST)
        self.parent = facts | {"run_id": "1" * 64, "issued": 100, "expires": 400}
        self.child = self.parent | {"run_id": "2" * 64, "image_sha256": "b" * 64}
        self.case = "P-LAUNCHER-ADMIT-CONTROL"
        self.plan = {
            "contract": fault.PLAN_CONTRACT, "parent_binding": self.parent, "child_binding": self.child,
            "artifacts": {"faults/writ-job-launcher": "c" * 64}, "cases": [self.case],
        }

    def test_binding_and_dispatch_require_all_cases(self):
        plan = fault.validate_plan(encode(self.plan), self.child)
        for changed in ({"child_binding": self.parent}, {"parent_binding": self.child},
                        {"cases": [self.case, self.case]}, {"cases": ["P-NET-POSITIVE"]}):
            with self.assertRaises(ValueError):
                fault.validate_plan(encode(self.plan | changed), self.child)
        for producers in ({}, {self.case: lambda _: {}}, {self.case: lambda _: True}):
            with self.assertRaises(ValueError):
                fault.dispatch(plan, producers)
        self.assertEqual(fault.dispatch(plan, {self.case: lambda binding: {"run_id": binding["run_id"]}}),
                         {self.case: {"run_id": self.child["run_id"]}})

    def test_fault_mode_restores_socket_after_observation_failure(self):
        approved = {name: f"{index:064x}" for index, name in enumerate(fault.ARTIFACTS)}
        with TemporaryDirectory() as directory:
            override = Path(directory) / "template.d/qualification.conf"
            with (patch.object(fault, "DROP_IN", override),
                  patch.object(fault, "artifact_digests", return_value=approved),
                  patch.object(fault.pwd, "getpwnam"),
                  patch.object(fault, "stable_inventory", return_value=fault.EMPTY),
                  patch.object(fault, "systemctl") as systemctl):
                with self.assertRaisesRegex(ValueError, "observation failed"):
                    with fault.activate_fault("network-visible", approved) as pins:
                        self.assertIn("PrivateNetwork=no\n", override.read_text())
                        self.assertEqual(pins["hello_launcher_digest"],
                                         "sha256:" + approved["faults/writ-job-launcher"])
                        raise ValueError("observation failed")
                self.assertFalse(override.parent.exists())
                self.assertEqual([call.args for call in systemctl.call_args_list],
                                 [("stop", fault.SOCKET), ("daemon-reload",), ("start", fault.SOCKET),
                                  ("stop", fault.SOCKET), ("daemon-reload",), ("start", fault.SOCKET)])

    def test_actual_behavior_change_requires_both_fault_role_digests_and_refusal(self):
        unit = "writ-job-launcher@4-test.service"
        pins = {"hello_launcher_digest": "sha256:" + "d" * 64, "hello_exec_digest": "sha256:" + "e" * 64}
        record = {"_SYSTEMD_UNIT": unit, "_SYSTEMD_INVOCATION_ID": "9" * 32,
                  "_SYSTEMD_CGROUP": "/writ.slice/writ-jobs.slice/" + unit,
                  "_UID": "0", "_PID": "122", "_EXE": str(fault.LAUNCHER)}
        baseline = {"connected": "1", "started": "0", "hello": "0", "outcome": "closed", "peer_uid": "0"}
        altered = baseline | {"hello": "1", "hello_build": "test-faults", "instance": "4-test",
                              "outcome": "refused:LAUNCH_PROFILE_UNKNOWN"} | pins
        before = json.dumps(record | {"MESSAGE": "writ-job-launcher: peer uid 812 refused"})
        after = json.dumps(record | {"MESSAGE": "writ-job-launcher: refused LAUNCH_PROFILE_UNKNOWN"})
        self.assertTrue(control.exact_comparison(baseline, before, fault.LAUNCHER, pins, 812, altered=False))
        self.assertTrue(control.exact_comparison(altered, after, fault.LAUNCHER, pins, 812, altered=True))
        for changed in ({"hello_exec_digest": "wrong"}, {"started": "1"}, {"instance": "other"}):
            self.assertFalse(control.exact_comparison(altered | changed, after, fault.LAUNCHER, pins, 812,
                                                      altered=True))


if __name__ == "__main__":
    unittest.main()
