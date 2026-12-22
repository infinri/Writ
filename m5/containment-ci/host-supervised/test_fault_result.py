import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from authority import ATTEMPT_SECONDS, open_ledger
from fault_evidence import ABSENCE_NAMESPACE, MEASURED_CONTRACT, PLAN_CONTRACT, PLAN_NAMESPACE
import fault_result
from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode


class FaultResultTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.db = open_ledger(self.root / fault_result.LEDGER_NAME)
        self.addCleanup(self.db.close)
        self.enterContext(patch.object(fault_result, "ROOT_UID", os.getuid()))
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
        self.deadline = self.child["issued"] + ATTEMPT_SECONDS
        self.db.execute("INSERT INTO attempts(id,binding,deadline,state) VALUES (?,?,?,'fault-running')",
                        (self.child["run_id"], encode(self.child), self.deadline))
        self.artifacts = {"fault-launcher": "c" * 64}
        self.case = "P-NET-CONTROL"
        self.plan = encode({
            "contract": PLAN_CONTRACT, "parent_binding": self.parent, "child_binding": self.child,
            "artifacts": self.artifacts, "cases": [self.case],
        })
        self.report = encode({
            "contract": MEASURED_CONTRACT, "parent_binding": self.parent, "child_binding": self.child,
            "artifacts": self.artifacts, "results": {self.case: {"exit_code": 0, "outcome": "pass"}},
            "observations": {self.case: {"measured": "synthetic fixture"}},
        })
        self.evidence = self.root / "fault-evidence"
        self.evidence.mkdir(mode=0o700)

    def sign(self, data, role, namespace):
        signature = self.root / f"{role}-{namespace}.sig"
        signature.write_bytes(subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", self.root / role, "-n", namespace],
            input=data, capture_output=True, check=True,
        ).stdout)
        return signature

    def record(self, *, raw=None, now=102, plan_role="owner", captured=False):
        signature = self.sign(self.plan, plan_role, PLAN_NAMESPACE)
        return fault_result.record_stopped_fault_report(
            self.db, self.plan, signature.read_bytes() if captured else signature, self.root / "owner.allowed",
            parent_binding=self.parent, collected_raw=self.report if raw is None else raw,
            evidence_root=self.evidence, controller_key=self.root / "controller",
            controller_signers=self.root / "controller.allowed", now=now,
        )

    def finalize(self, receipt, *, role="observer", now=103):
        return fault_result.finalize_fault_report(
            self.db, receipt, self.sign(receipt, role, ABSENCE_NAMESPACE), evidence_root=self.evidence,
            parent_binding=self.parent, child_binding=self.child, owner_signers=self.root / "owner.allowed",
            controller_signers=self.root / "controller.allowed", observer_signers=self.root / "observer.allowed",
            now=now,
        )

    def test_stopped_report_then_independent_cleanup_produces_exact_package(self):
        digest = self.record(captured=True)
        self.assertEqual(digest, hashlib.sha256(self.report).hexdigest())
        self.assertEqual(fault_result.fault_observation(self.db, self.child["run_id"]), (self.child, digest))
        self.assertFalse((self.evidence / self.parent["run_id"]).exists())
        receipt = fault_result.fault_absence_payload(self.db, self.child)
        final = self.finalize(receipt)
        self.assertEqual(final, self.evidence / self.parent["run_id"])
        self.assertEqual(set(path.name for path in final.iterdir()), {
            "absence.json", "absence.json.sig", "plan.json", "plan.json.sig", "report.json", "report.json.sig",
        })
        self.assertEqual((final / "report.json").read_bytes(), self.report)
        self.assertEqual((final / "absence.json").read_bytes(), receipt)
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-complete",))
        self.assertEqual(self.finalize(receipt), final)

    def test_refuses_wrong_owner_expired_or_mismatched_guest_bytes(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.record(plan_role="observer")
        with self.assertRaisesRegex(ValueError, "expired"):
            self.record(now=self.deadline)
        with self.assertRaisesRegex(ValueError, "fault report"):
            self.record(raw=b'{}\n')
        self.assertEqual(list(self.evidence.iterdir()), [])
        with self.assertRaisesRegex(ValueError, "no exact evidenced"):
            fault_result.fault_observation(self.db, self.child["run_id"])

    def test_staging_and_observer_refuse_a_changed_child_deadline(self):
        self.db.execute("UPDATE attempts SET deadline=?", (self.deadline + 1,))
        with self.assertRaisesRegex(ValueError, "differs from its admission"):
            self.record()
        self.assertEqual(list(self.evidence.iterdir()), [])
        self.db.execute("UPDATE attempts SET deadline=?", (self.deadline,))
        self.record()
        self.db.execute("UPDATE attempts SET deadline=?", (self.deadline + 1,))
        with self.assertRaisesRegex(ValueError, "differs from its admission"):
            fault_result.fault_absence_payload(self.db, self.child)

    def test_failed_cleanup_authentication_cannot_make_package_visible(self):
        self.record()
        receipt = fault_result.fault_absence_payload(self.db, self.child)
        with self.assertRaises(subprocess.CalledProcessError):
            self.finalize(receipt, role="controller")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.finalize(receipt + b' ')
        self.assertFalse((self.evidence / self.parent["run_id"]).exists())
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-evidenced",))
        self.assertTrue(self.finalize(receipt).is_dir())

    def test_finalize_recovers_after_receipt_staging_write_is_interrupted(self):
        self.record()
        receipt = fault_result.fault_absence_payload(self.db, self.child)
        pending = self.evidence / ("." + self.child["run_id"] + ".pending")
        write = fault_result.write_private

        def interrupted(path, data):
            if path.name == "absence.json":
                path.write_bytes(data[:8])
                raise OSError("synthetic receipt write interruption")
            return write(path, data)

        with patch.object(fault_result, "write_private", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "receipt write interruption"):
                self.finalize(receipt)
        self.assertFalse((pending / "absence.json").exists())
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-evidenced",))
        retained_signature = (pending / "absence.json.sig").read_bytes()
        final = self.finalize(receipt)
        self.assertEqual((final / "absence.json").read_bytes(), receipt)
        self.assertEqual((final / "absence.json.sig").read_bytes(), retained_signature)

    def test_finalize_recovers_after_commit_before_publication(self):
        self.record()
        receipt = fault_result.fault_absence_payload(self.db, self.child)
        rename = Path.rename

        def interrupted(path, target):
            if target == self.evidence / self.parent["run_id"]:
                raise OSError("synthetic interruption")
            return rename(path, target)

        with patch.object(Path, "rename", interrupted):
            with self.assertRaisesRegex(OSError, "synthetic interruption"):
                self.finalize(receipt)
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-complete",))
        self.assertFalse((self.evidence / self.parent["run_id"]).exists())
        self.assertEqual((self.finalize(receipt, now=self.deadline) / "absence.json").read_bytes(), receipt)

    def test_first_finalize_rejects_late_receipt_and_changed_deadline(self):
        self.record()
        receipt = fault_result.fault_absence_payload(self.db, self.child)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.finalize(receipt, now=self.deadline)
        self.db.execute("UPDATE attempts SET deadline=?", (self.deadline + 1,))
        with self.assertRaisesRegex(ValueError, "differs from its admission"):
            self.finalize(receipt)
        self.assertFalse((self.evidence / self.parent["run_id"]).exists())
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-evidenced",))

    def test_finalize_compare_and_swap_checks_time_after_signature_verification(self):
        self.record()
        receipt = fault_result.fault_absence_payload(self.db, self.child)
        with patch.object(fault_result.time, "time", side_effect=[self.deadline - 1, self.deadline]):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                self.finalize(receipt, now=None)
        self.assertFalse((self.evidence / self.parent["run_id"]).exists())
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-evidenced",))

    def test_interrupted_partial_staging_does_not_claim_the_pending_path(self):
        write = fault_result.write_private

        def interrupted(path, raw):
            if path.name == "report.json":
                raise OSError("synthetic staging interruption")
            return write(path, raw)

        with patch.object(fault_result, "write_private", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "staging interruption"):
                self.record()
        staged, = self.evidence.iterdir()
        self.assertIn(".staging-", staged.name)
        self.assertEqual(set(path.name for path in staged.iterdir()), {"plan.json", "plan.json.sig"})
        self.assertEqual(self.record(), hashlib.sha256(self.report).hexdigest())
        self.assertTrue(staged.is_dir())

    def interrupt_before_ledger_commit(self):
        self.db.execute("""CREATE TRIGGER interrupt_record BEFORE UPDATE ON attempts
                           BEGIN SELECT RAISE(ABORT, 'synthetic ledger interruption'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "ledger interruption"):
            self.record()
        self.db.execute("DROP TRIGGER interrupt_record")
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-running",))
        pending, = self.evidence.iterdir()
        self.assertTrue(pending.name.endswith(".pending"))
        return pending

    def test_complete_pending_report_reused_after_interrupted_cas(self):
        pending = self.interrupt_before_ledger_commit()
        inode = (pending / "report.json").stat().st_ino
        self.assertEqual(self.record(), hashlib.sha256(self.report).hexdigest())
        self.assertEqual((pending / "report.json").stat().st_ino, inode)
        self.assertEqual(list(self.evidence.iterdir()), [pending])
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-evidenced",))

    def test_complete_pending_report_requires_the_actual_controller_signer(self):
        pending = self.interrupt_before_ledger_commit()
        foreign_signature = self.sign(self.report, "observer", fault_result.REPORT_NAMESPACE).read_bytes()
        signature = pending / "report.json.sig"
        signature.write_bytes(foreign_signature)
        with self.assertRaises(subprocess.CalledProcessError):
            self.record()
        self.assertEqual(signature.read_bytes(), foreign_signature)
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("fault-running",))
