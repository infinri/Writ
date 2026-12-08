import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from authority import absence_record
from fault_evidence import (
    ABSENCE_NAMESPACE, MEASURED_CONTRACT, PLAN_CONTRACT, PLAN_NAMESPACE, REPORT_NAMESPACE,
    verify_authorized_fault_report, verify_fault_report,
)
from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode, validate_observations


class FaultEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name)
        for role in ("owner", "controller", "observer"):
            key = cls.root / role
            subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key],
                           check=True)
            key.with_suffix(".allowed").write_text(role + " " + key.with_suffix(".pub").read_text())

    def setUp(self):
        facts = {key: "a" * length for key, length in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=321, manifest_sha256=MANIFEST)
        self.parent = {**facts, "run_id": "1" * 64, "issued": 100, "expires": 400}
        self.child = {**facts, "run_id": "2" * 64, "issued": 101, "expires": 401,
                      "image_sha256": "b" * 64}
        self.artifacts = {"fault-launcher": "c" * 64, "fault-exec": "d" * 64}
        self.cases = ("P-NET-CONTROL", "P-JOB-IDENTITY-CONTROL")
        self.rows = {case: {"exit_code": 0, "outcome": "pass"} for case in self.cases}
        self.report = {"contract": MEASURED_CONTRACT, "parent_binding": self.parent,
                       "child_binding": self.child, "artifacts": self.artifacts, "results": self.rows,
                       "observations": {case: {"fixture": True} for case in self.cases}}

    def test_paired_control_names_refuse_unmeasured_observations(self):
        for case in ("P-FD-CONTROL", "P-JOB-DENY-CONTROL"):
            report = self.report | {"results": {case: {"outcome": "pass", "exit_code": 0}},
                                    "observations": {case: {"fixture": True}}}
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.verify(raw=encode(report), required_cases=[case])

    def signature(self, raw, role, namespace):
        signature = self.root / f"{role}-{namespace}.sig"
        signature.write_bytes(subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", self.root / role, "-n", namespace],
            input=raw, capture_output=True, check=True,
        ).stdout)
        return signature

    def verify(self, *, raw=None, receipt=None, report_role="controller",
               report_namespace=REPORT_NAMESPACE, receipt_role="observer", **expected):
        raw = encode(self.report) if raw is None else raw
        if receipt is None:
            receipt = absence_record(self.child, hashlib.sha256(raw).hexdigest())
        approval = {"parent_binding": self.parent, "child_binding": self.child,
                    "approved_artifacts": self.artifacts, "required_cases": self.cases}
        return verify_fault_report(
            raw, self.signature(raw, report_role, report_namespace), self.root / "controller.allowed",
            receipt, self.signature(receipt, receipt_role, ABSENCE_NAMESPACE),
            self.root / "observer.allowed", **(approval | expected),
        )

    def test_owner_plan_binds_active_parent_and_expected_report(self):
        raw = encode(self.report)
        receipt = absence_record(self.child, hashlib.sha256(raw).hexdigest())
        plan = {"contract": PLAN_CONTRACT, "parent_binding": self.parent, "child_binding": self.child,
                "artifacts": self.artifacts, "cases": sorted(self.cases)}
        report_args = (raw, self.signature(raw, "controller", REPORT_NAMESPACE), self.root / "controller.allowed",
                       receipt, self.signature(receipt, "observer", ABSENCE_NAMESPACE), self.root / "observer.allowed")

        def verify(candidate, parent=self.parent):
            return verify_authorized_fault_report(
                candidate, signed, self.root / "owner.allowed", *report_args, parent_binding=parent,
            )

        signed = self.signature(encode(plan), "owner", PLAN_NAMESPACE)
        self.assertEqual(verify(encode(plan)), self.rows)
        with self.assertRaisesRegex(ValueError, "admitted parent"):
            verify(encode(plan), parent=self.parent | {"run_id": "3" * 64})
        with self.assertRaises(subprocess.CalledProcessError):
            verify(encode(plan | {"artifacts": {"fault-exec": "e" * 64}}))
        with self.assertRaisesRegex(ValueError, "canonical fault plan cases"):
            verify(encode(plan | {"cases": [self.cases[0], self.cases[0]]}))

    def test_returns_only_the_required_control_cases_after_both_signatures(self):
        self.assertEqual(self.verify(), self.rows)

    def test_signed_legacy_report_cannot_award_rows(self):
        legacy = self.report | {"contract": "writ-m5a12-fault-report/1"}
        del legacy["observations"]
        with self.assertRaisesRegex(ValueError, "stopped-disk case observations"):
            self.verify(raw=encode(legacy))

    def test_finite_observation_numbers_are_required_in_both_report_formats(self):
        fault = encode(self.report | {
            "observations": {case: {"elapsed": 1.25} for case in self.cases},
        })
        ordinary = encode({
            "binding": self.parent, "reference": {"elapsed": 1.25},
            "desktop": {}, "deployment": {},
        })
        self.assertEqual(self.verify(raw=fault), self.rows)
        validate_observations(ordinary, self.parent)
        for token in (b"NaN", b"Infinity", b"-Infinity", b"1e9999"):
            with self.subTest(token=token):
                with self.assertRaisesRegex(ValueError, "non-finite evidence number"):
                    self.verify(raw=fault.replace(b"1.25", token))
                with self.assertRaisesRegex(ValueError, "non-finite evidence number"):
                    validate_observations(ordinary.replace(b"1.25", token), self.parent)
        with self.assertRaises(ValueError):
            encode({"elapsed": float("nan")})

    def test_rejects_report_signer_or_namespace_reuse(self):
        for wrong in ({"report_role": "observer"}, {"receipt_role": "controller"},
                      {"report_namespace": "writ-m5a12-results-v1"}):
            with self.subTest(wrong=wrong), self.assertRaises(subprocess.CalledProcessError):
                self.verify(**wrong)

    def test_cleanup_is_bound_to_child_and_hash_of_exact_report(self):
        raw = encode(self.report)
        receipt = absence_record(self.child, hashlib.sha256(raw).hexdigest())
        changed = self.report | {
            "observations": {case: {"fixture": "changed"} for case in self.cases},
        }
        with self.assertRaisesRegex(ValueError, "cleanup"):
            self.verify(raw=encode(changed), receipt=receipt)
        for receipt in (
            absence_record(self.parent, hashlib.sha256(raw).hexdigest()),
            absence_record(self.child, "e" * 64),
            encode({"binding": self.child, "evidence_sha256": hashlib.sha256(raw).hexdigest(),
                    "absent": ["guest", "overlay", "seed"]}),
        ):
            with self.subTest(receipt=receipt), self.assertRaisesRegex(ValueError, "cleanup"):
                self.verify(raw=raw, receipt=receipt)

    def test_rejects_malformed_approval_and_misbound_role(self):
        for changes in ({"image_sha256": self.parent["image_sha256"]},
                        {"run_id": self.parent["run_id"]}, {"source_sha": "c" * 40}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "fault attempt"):
                self.verify(child_binding=self.child | changes)
        with self.assertRaisesRegex(ValueError, "artifact bindings"):
            self.verify(approved_artifacts={"fault-exec": "some-digest"})

    def test_rejects_unapproved_artifact_attempt_and_noncanonical_results(self):
        for changes in (
            {"parent_binding": self.parent | {"run_id": "5" * 64}},
            {"child_binding": self.child | {"run_id": "5" * 64}},
            {"artifacts": self.artifacts | {"fault-exec": "5" * 64}},
            {"results": self.rows | {"P-FD-CONTROL": {"exit_code": 0, "outcome": "pass"}}},
            {"results": {"P-NET-CONTROL": self.rows["P-NET-CONTROL"]}},
            {"results": self.rows | {"P-NET-CONTROL": {"exit_code": False, "outcome": "pass"}}},
            {"results": self.rows | {"P-NET-CONTROL": {"exit_code": 1, "outcome": "fail"}}},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "fault report"):
                self.verify(raw=encode(self.report | changes))
        with self.assertRaisesRegex(ValueError, "fault report"):
            self.verify(raw=b" " + encode(self.report))

    def test_rejects_unassigned_case_classes(self):
        for cases in ([], ["P-DUMMY-CONTROL"], ["P-FD-POSITIVE"], ["P-AGENT-DESKTOP-CONTROL"], ["BROKER-CRASH"]):
            with self.subTest(cases=cases), self.assertRaisesRegex(ValueError, "control cases"):
                self.verify(required_cases=cases)


if __name__ == "__main__":
    unittest.main()
