import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from authority import absence_record, verify_signature
from fault_evidence import ABSENCE_NAMESPACE, MEASURED_CONTRACT, PLAN_CONTRACT, PLAN_NAMESPACE, REPORT_NAMESPACE
from fault_publication import NAMESPACE, PACKAGE_DIR, RECORD_STEM, fault_provenance, verify_fault_publication
from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode


class FaultPublicationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.enterContext(patch("fault_publication.ROOT_UID", os.getuid()))
        for role in ("controller", "observer", "owner"):
            key = self.root / role
            subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key],
                           check=True)
            key.with_suffix(".allowed").write_text(role + " " + key.with_suffix(".pub").read_text())
        facts = {key: "a" * length for key, length in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=321, manifest_sha256=MANIFEST)
        self.parent = {**facts, "run_id": "1" * 64, "issued": 100, "expires": 400}
        self.child = {**facts, "run_id": "2" * 64, "issued": 101, "expires": 401,
                      "image_sha256": "b" * 64}
        self.case = "P-NET-CONTROL"
        self.row = {"exit_code": 0, "outcome": "pass"}
        self.result = encode({"binding": self.parent, "results": {self.case: self.row}})
        self.evidence = self.root / "evidence"
        self.package = self.evidence / PACKAGE_DIR
        self.evidence.mkdir(mode=0o750)
        self.package.mkdir(mode=0o750)
        self.report = self.write_package({"fault-launcher": "c" * 64})
        self.sign_provenance(self.result)

    @staticmethod
    def store(path, raw):
        path.write_bytes(raw)
        path.chmod(0o640)

    def sign(self, raw, signature, role, namespace):
        self.store(signature, subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", self.root / role, "-n", namespace],
            input=raw, capture_output=True, check=True,
        ).stdout)

    def write_package(self, artifacts):
        plan = encode({"contract": PLAN_CONTRACT, "parent_binding": self.parent,
                       "child_binding": self.child, "cases": [self.case], "artifacts": artifacts})
        report = encode({"contract": MEASURED_CONTRACT, "parent_binding": self.parent, "child_binding": self.child,
                         "results": {self.case: self.row}, "artifacts": artifacts,
                         "observations": {self.case: {"fixture": True}}})
        receipt = absence_record(self.child, hashlib.sha256(report).hexdigest())
        for name, raw, role, namespace in (
            ("plan", plan, "owner", PLAN_NAMESPACE),
            ("report", report, "controller", REPORT_NAMESPACE),
            ("absence", receipt, "observer", ABSENCE_NAMESPACE),
        ):
            self.store(self.package / (name + ".json"), raw)
            self.sign(raw, self.package / (name + ".json.sig"), role, namespace)
        return report

    def sign_provenance(self, result, *, role="controller", namespace=NAMESPACE):
        raw = fault_provenance(self.parent, result, self.report)
        self.store(self.evidence / (RECORD_STEM + ".json"), raw)
        self.sign(raw, self.evidence / (RECORD_STEM + ".sig"), role, namespace)

    def verify(self, result=None):
        verify_fault_publication(self.evidence, self.root, self.parent,
                                 self.result if result is None else result)

    def test_checks_the_shared_package_and_signed_link(self):
        self.verify()

    def test_verifies_the_bounded_signature_records(self):
        with (patch("fault_publication.verify_signature", wraps=verify_signature) as provenance,
              patch("fault_evidence.verify_signature", wraps=verify_signature) as package):
            self.verify()
        self.assertEqual(provenance.call_args.args[1],
                         (self.evidence / (RECORD_STEM + ".sig")).read_bytes())
        self.assertEqual([call.args[1] for call in package.call_args_list],
                         [(self.package / (name + ".json.sig")).read_bytes()
                          for name in ("plan", "report", "absence")])

    def test_different_valid_child_report_cannot_reuse_provenance(self):
        self.write_package({"fault-launcher": "d" * 64})
        with self.assertRaisesRegex(ValueError, "signed provenance differs"):
            self.verify()

    def test_link_is_bound_to_ordinary_result_hash_and_exact_child_rows(self):
        changed = encode({"binding": self.parent,
                          "results": {self.case: self.row, "P-FD-CONTROL": self.row}})
        with self.assertRaisesRegex(ValueError, "signed provenance differs"):
            self.verify(changed)
        self.sign_provenance(changed)
        with self.assertRaisesRegex(ValueError, "fault claims differ"):
            self.verify(changed)

    def test_refuses_wrong_provenance_signer_or_namespace(self):
        for kwargs in ({"role": "observer"}, {"namespace": REPORT_NAMESPACE}):
            with self.subTest(kwargs=kwargs):
                self.sign_provenance(self.result, **kwargs)
                with self.assertRaises(subprocess.CalledProcessError):
                    self.verify()

    def test_requires_independent_owner_controller_and_observer_signatures(self):
        for name, wrong, namespace in (
            ("plan", "controller", PLAN_NAMESPACE),
            ("report", "owner", REPORT_NAMESPACE),
            ("absence", "controller", ABSENCE_NAMESPACE),
        ):
            with self.subTest(name=name):
                signature = self.package / (name + ".json.sig")
                original = signature.read_bytes()
                raw = (self.package / (name + ".json")).read_bytes()
                self.sign(raw, signature, wrong, namespace)
                with self.assertRaises(subprocess.CalledProcessError):
                    self.verify()
                self.store(signature, original)

    def test_refuses_group_writable_or_symlinked_mirror_evidence(self):
        report = self.package / "report.json"
        report.chmod(0o660)
        with self.assertRaisesRegex(ValueError, "unsafe metadata"):
            self.verify()
        preserved = self.root / "preserved.json"
        report.rename(preserved)
        report.symlink_to(preserved)
        with self.assertRaises(OSError):
            self.verify()
