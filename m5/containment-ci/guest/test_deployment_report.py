import hashlib
import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deployment_report import (
    ACTIVE_CONFIG, CANDIDATE, CASES, PROVISION, REGISTRY, REPORT, SCENARIO, SETTINGS, TEMPLATE,
    build_report, check_broker_inputs, prepare_governed_runner,
)
from gate_evidence import EXPECTED_PAIRS, MANIFEST, REF, REPO, encode, parse, validate_deployment_proof


class DeploymentReportTests(unittest.TestCase):
    def setUp(self):
        self.manifest = (
            pathlib.Path(__file__).parents[1] / "host-supervised" / "required-results.json"
        ).read_bytes()
        self.binding = {
            "repo": REPO, "ref": REF, "pr": 123,
            "source_sha": "a" * 40, "base_sha": "b" * 40, "head_sha": "c" * 40,
            "control_sha": "d" * 40, "source_archive_sha256": "a" * 64,
            "image_sha256": "b" * 64, "manifest_sha256": MANIFEST,
            "run_id": "c" * 64, "issued": 100, "expires": 400,
        }
        self.results = {name: {"outcome": "pass", "exit_code": 0} for name in CASES}
        self.static = {"contract": "writ-static-facts/1", "facts": {"process": "uid=100"}}

    def report(self):
        return parse(build_report(self.binding, self.manifest, self.results, self.static))

    def test_every_pair_is_bound_to_attempt_and_fault_rows_stay_outside_proof(self):
        result = self.report()
        self.assertEqual(result["qualification_binding"], self.binding)
        self.assertEqual(result["static_facts"], self.static)
        self.assertEqual(sum(len(row["measured_cases"]) for row in result["probes"]), 44)
        self.assertEqual({row["id"] for row in result["probes"]}, EXPECTED_PAIRS)
        self.assertEqual(
            {case for row in result["probes"] for case in row["measured_cases"]}, CASES
        )

    def test_host_checks_every_readiness_pair_and_protected_input_digest(self):
        inputs = {path: b"fixture" for path in (TEMPLATE, PROVISION, SCENARIO, REGISTRY, SETTINGS)}
        report = parse(build_report(self.binding, self.manifest, self.results, self.static,
                                    protected_inputs=inputs))
        validate_deployment_proof(report, self.binding)
        substituted = report["protected_input_sha256"].copy()
        substituted["/etc/writ/other.json"] = substituted.pop(str(SETTINGS))
        for change in (
            {"protected_input_sha256": substituted},
            {"qualification_binding": self.binding | {"source_sha": "f" * 40}},
            {"probes": report["probes"][:-1]},
            {"static_facts": {"contract": "writ-static-facts/1", "facts": {}}},
            {"protected_input_sha256": {}},
        ):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    validate_deployment_proof(report | change, self.binding)

    def test_missing_control_cannot_reach_privileged_preparation(self):
        del self.results["P-AGENT-DESKTOP-CONTROL"]
        with patch("deployment_report.confirm_guest") as guard:
            with self.assertRaisesRegex(ValueError, "P-AGENT-DESKTOP-CONTROL"):
                prepare_governed_runner(self.binding, self.manifest, self.results)
        guard.assert_not_called()

    def test_unexpected_or_invalid_result_cannot_reach_privileged_preparation(self):
        passed = {"outcome": "pass", "exit_code": 0}
        for name, row in (("BROKER-CRASH", passed), ("unknown-row", passed),
                          ("SUPERVISOR-CRASH", {"outcome": "pass", "exit_code": False})):
            with self.subTest(name=name), patch("deployment_report.confirm_guest") as guard:
                with self.assertRaisesRegex(ValueError, "result before governed cutover"):
                    prepare_governed_runner(self.binding, self.manifest, self.results | {name: row})
                guard.assert_not_called()

        self.results["SUPERVISOR-CRASH"] = passed
        self.assertEqual(sum(len(row["measured_cases"]) for row in self.report()["probes"]), 44)

    def test_wrong_manifest_and_non_integer_exit_are_refused(self):
        self.results["P-FD-CONTROL"]["exit_code"] = False
        with self.assertRaisesRegex(ValueError, "P-FD-CONTROL"):
            self.report()
        self.manifest = b"[]\n"
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            self.report()

    def test_candidate_rejects_unpinned_runner_before_reading_its_inputs(self):
        advisory = encode({})
        candidate = encode({"runner": "/etc/writ/other.json", "deployment": {"report": str(REPORT)},
                            "ledger": "/var/lib/writ/ledger.db", "snapshots": "/var/lib/writ/snapshots.db"})
        with (
            patch("deployment_report.confirm_guest"),
            patch("deployment_report.service_pid", return_value=101),
            patch("deployment_report.read_control_file", side_effect=[advisory, candidate]) as read,
        ):
            with self.assertRaisesRegex(ValueError, "pinned runner-settings path"):
                prepare_governed_runner(self.binding, self.manifest, self.results)
        self.assertEqual([call.args[0] for call in read.call_args_list], [ACTIVE_CONFIG, TEMPLATE])

    def test_deployment_requires_live_static_fact_object(self):
        self.static["facts"] = {}
        with self.assertRaisesRegex(ValueError, "invalid live static facts"):
            self.report()


    def test_failed_governed_start_restores_exact_advisory_config(self):
        original = encode({
            "ledger": "/var/lib/writ/advisory/ledger.db",
            "snapshots": "/var/lib/writ/advisory/snapshots.db",
            "sockets": {"activation": "systemd"},
        })
        candidate = encode({
            "ledger": "/var/lib/writ/governed/ledger.db",
            "snapshots": "/var/lib/writ/governed/snapshots.db",
            "sockets": {"activation": "systemd"},
            "runner": str(SETTINGS),
            "deployment": {"report": str(REPORT), "report_digest": "sha256:" + "0" * 64},
        })
        inputs = {TEMPLATE: candidate, PROVISION: b"{}", SCENARIO: b"{}",
                  REGISTRY: b"{}", SETTINGS: b"{}"}
        reads = {ACTIVE_CONFIG: original, **inputs}
        writes = {}

        def install(path, raw, *, gid):
            self.assertEqual(gid, 990)
            writes[path] = raw
            return "sha256:" + "b" * 64

        with (
            patch("deployment_report.confirm_guest"),
            patch("deployment_report.service_pid", return_value=101),
            patch("deployment_report.read_control_file", side_effect=reads.__getitem__),
            patch("deployment_report.check_fresh_store") as check,
            patch("deployment_report.read_scenario"),
            patch("deployment_report.check_broker_inputs"),
            patch("deployment_report.pwd.getpwnam", return_value=SimpleNamespace(pw_uid=990, pw_gid=990)),
            patch("deployment_report.observe_static_facts", return_value=self.static),
            patch("deployment_report.write_report", side_effect=install),
            patch("deployment_report.command") as invoke,
            patch("deployment_report.os.replace") as replace,
            patch("deployment_report.sync_directory") as sync,
            patch("deployment_report.expect_governed", side_effect=ValueError("startup failed")),
        ):
            with self.assertRaisesRegex(ValueError, "startup failed"):
                prepare_governed_runner(self.binding, self.manifest, self.results)

        restore = ACTIVE_CONFIG.with_name(".service.unverified.restore")
        self.assertEqual(writes[restore], original)
        self.assertEqual(parse(writes[REPORT])["protected_input_sha256"],
                         {str(path): hashlib.sha256(raw).hexdigest() for path, raw in inputs.items()})
        self.assertEqual(parse(writes[CANDIDATE])["deployment"]["report_digest"], "sha256:" + "b" * 64)
        self.assertEqual(check.call_count, 3)
        self.assertEqual([call.args for call in sync.call_args_list],
                         [(ACTIVE_CONFIG.parent,), (ACTIVE_CONFIG.parent,)])
        self.assertEqual([call.args for call in replace.call_args_list],
                         [(CANDIDATE, ACTIVE_CONFIG), (restore, ACTIVE_CONFIG)])
        calls = [call.args[0] for call in invoke.call_args_list]
        self.assertIn("--init-runner", calls[0])
        self.assertEqual([argv[1] for argv in calls[1:]], ["stop", "start", "stop", "start"])


    def test_broker_inputs_bind_proposals_to_provisioned_workflow(self):
        scope = {"tenant_id": "t1", "project_id": "p1"}
        provision = {**scope, "workflow": {"id": "wf", "initial_state": "verifying"},
                     "initial_revision": 0,
                     "requirements": {"criteria": [{"criterion_id": "build", "required_class": "mechanical"}]},
                     "evaluators": [
                         {"evaluator_id": "ci", "criteria": ["build"],
                          "command": {"command_id": "original"}},
                         {"evaluator_id": "ci-next", "criteria": ["build"],
                          "command": {"command_id": "successor"}},
                     ]}
        proposal = {"idempotency_key": "original", "expected_state_revision": 0,
                    "action": {"kind": "runner.evaluate", "requested_capabilities": [],
                               "resource": {"canonical_resource_id": "workflow:t1/p1/wf"},
                               "attributes": {"workflow_id": "wf", "from_state": "verifying",
                                              "to_state": "accepted", "criterion_id": "build",
                                              "evaluator_id": "ci"}}}
        action = proposal["action"]
        successor = {**proposal, "idempotency_key": "next", "action": {
            **action, "attributes": {**action["attributes"], "evaluator_id": "ci-next"},
        }}
        scenario = {**scope, "original": proposal, "successor": successor}
        config = {"host_bindings": [scope]}
        check_broker_inputs(config, provision, scenario)
        with self.assertRaisesRegex(ValueError, "successor disagrees"):
            check_broker_inputs(config, provision,
                                dict(scenario, successor=dict(scenario["successor"], expected_state_revision=True)))
        with self.assertRaisesRegex(ValueError, "distinct idempotency"):
            check_broker_inputs(config, provision, dict(scenario, successor=proposal))
        with self.assertRaisesRegex(ValueError, "distinct commands"):
            check_broker_inputs(config, provision,
                                dict(scenario, successor=dict(proposal, idempotency_key="next")))


if __name__ == "__main__":
    unittest.main()
