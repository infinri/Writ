"""Exercise offline input reproduction using an isolated synthetic Git repository."""

from functools import partial
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
VERIFY = runpy.run_path(str(HERE / "verify-review-inputs.py"))
MANIFEST = VERIFY["MANIFEST_PATH"]

from authority import APPROVAL_NAMESPACE, absence_record  # noqa: E402
from fault_evidence import (  # noqa: E402
    ABSENCE_NAMESPACE, FAULT_ONLY_CASES, MEASURED_CONTRACT, PLAN_CONTRACT, PLAN_NAMESPACE, REPORT_NAMESPACE,
)
from fault_publication import NAMESPACE, PACKAGE_DIR, RECORD_STEM, fault_provenance  # noqa: E402
from gate_evidence import DEPLOYMENT_INPUT_PATHS, readiness_probes  # noqa: E402
import resolve_facts  # noqa: E402
from job_denial_evidence import validate_job_denial_comparison, validate_job_denial_pair  # noqa: E402
from test_descriptor_evidence import fd_control  # noqa: E402
from test_publish_status import paired_records  # noqa: E402


class ReviewInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.checkout = Path(temporary.name) / "repo"
        self.checkout.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        manifest = self.checkout / MANIFEST
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes((HERE.parents[2] / MANIFEST).read_bytes())
        self.git("add", MANIFEST)
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD").decode().strip()
        tree = self.git("rev-parse", "HEAD^{tree}").decode().strip()
        head = self.git("commit-tree", tree, "-p", base, "-m", "head").decode().strip()
        source = self.git("commit-tree", tree, "-p", base, "-p", head, "-m", "merge").decode().strip()
        self.archive = self.checkout.parent / "source.tar"
        self.archive.write_bytes(self.git("archive", "--format=tar", source))
        self.image = self.checkout.parent / "image"
        self.image.write_bytes(b"synthetic, unbootable image")
        self.binding = {
            "repo": "infinri/Writ", "ref": "refs/heads/v2/architecture-rebuild", "pr": 1,
            "source_sha": source, "base_sha": base, "head_sha": head, "control_sha": base,
            "source_archive_sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            "image_sha256": hashlib.sha256(self.image.read_bytes()).hexdigest(),
            "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "issued": 100, "expires": 400, "run_id": "a" * 64,
        }

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.checkout, *args])

    def verify(self, changes=None, *, image=None, stopped_disk=None, expected_deployment_inputs=None,
               prepared_deployment_inputs=None, publication=None, owner_approval=None,
               incomplete_stopped_disk=None, fault_package=None, incomplete_absence=None, recovered_absence=None):
        binding = VERIFY["encode"](self.binding | (changes or {}))
        return VERIFY["verify_inputs"](
            self.checkout, self.archive, binding, image, stopped_disk=stopped_disk,
            expected_deployment_inputs=expected_deployment_inputs,
            prepared_deployment_inputs=prepared_deployment_inputs, publication=publication,
            owner_approval=owner_approval, incomplete_stopped_disk=incomplete_stopped_disk,
            fault_package=fault_package, incomplete_absence=incomplete_absence, recovered_absence=recovered_absence,
        )

    def stopped_disk_records(self):
        evidence = self.checkout.parent / "records"
        evidence.mkdir()
        manifest = json.loads((HERE.parents[2] / MANIFEST).read_bytes())
        result = {"binding": self.binding, "results": dict.fromkeys(manifest, {"outcome": "pass", "exit_code": 0})}
        proof = {
            "contract": "writ-readiness/1", "governed_ready": True, "blocking": [],
            "probes": readiness_probes(), "qualification_binding": self.binding,
            "static_facts": {"contract": "writ-static-facts/1", "facts": {"process": "uid=100"}},
            "protected_input_sha256": dict.fromkeys(DEPLOYMENT_INPUT_PATHS, "b" * 64),
        }
        observations = {"binding": self.binding, "reference": {}, "desktop": {}, "deployment": proof}
        broker = {"binding": self.binding, "observation": {
            "run_id": self.binding["run_id"], "source_sha": self.binding["source_sha"],
            "original_broker_pid": 101, "restarted_broker_pid": 102, "workload_pids": [103, 104],
            "original_permit": "permit-1", "original_receipt": "sha256:" + "c" * 64,
            "original_outcome": "unknown_reconcile", "replay_refusal": "RECONCILIATION_REQUIRED",
            "launcher_unit": "writ-job-launcher@fixture.service",
            "successor_permit": "permit-2", "successor_receipt": "sha256:" + "d" * 64,
            "successor_attestation": "att-permit-2",
        }}
        for filename, record in (("stopped-disk-result.json", result), ("observations.json", observations),
                                 ("broker-crash.json", broker)):
            (evidence / filename).write_bytes(VERIFY["encode"](record))
        return evidence

    def test_refuses_unsafe_local_observations(self):
        evidence = self.stopped_disk_records()
        observations = evidence / "observations.json"
        renamed = observations.rename(evidence / "saved.json")
        observations.symlink_to(renamed)
        with self.assertRaises(OSError):
            self.verify(stopped_disk=evidence)
        observations.unlink()
        os.mkfifo(observations)
        with self.assertRaisesRegex(ValueError, "unsafe metadata"):
            self.verify(stopped_disk=evidence)

    def test_authenticates_complete_publication_copy_with_ephemeral_authorities(self):
        stopped = self.stopped_disk_records()
        publication = stopped.parent / "publication"
        receipts = stopped.parent / "receipts"
        signers = stopped.parent / "signers"
        package = publication / PACKAGE_DIR
        package.mkdir(parents=True)
        receipts.mkdir()
        signers.mkdir()
        for role in ("owner", "controller", "observer"):
            key = signers / role
            subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key],
                           check=True)
            key.with_suffix(".allowed").write_text(f"{role} " + key.with_suffix(".pub").read_text())

        def signed(path, raw, signature, role, namespace):
            path.write_bytes(raw)
            signature.write_bytes(subprocess.run(
                ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", signers / role, "-n", namespace],
                input=raw, capture_output=True, check=True,
            ).stdout)

        approval = stopped.parent / "approval.json"
        approval_signature = approval.with_suffix(".sig")
        signed(approval, VERIFY["encode"](self.binding), approval_signature, "owner", APPROVAL_NAMESPACE)
        owner_approval = approval_signature, signers / "owner.allowed"
        verified = subprocess.run(
            ["/usr/bin/python3", "-B", HERE / "verify-review-inputs.py", self.checkout, self.archive, approval,
             "--owner-approval", *owner_approval],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("owner signature authenticates the exact supplied attempt binding", verified.stdout)
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify({"run_id": "0" * 64}, owner_approval=owner_approval)

        signed(approval, approval.read_bytes(), approval_signature, "controller", APPROVAL_NAMESPACE)
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify(owner_approval=owner_approval)
        signed(approval, approval.read_bytes(), approval_signature, "owner", APPROVAL_NAMESPACE)

        result = (stopped / "stopped-disk-result.json").read_bytes()
        signed(publication / "result.json", result, publication / "result.sig",
               "controller", "writ-m5a12-results-v1")
        run_id = self.binding["run_id"]
        ordinary_receipt = absence_record(self.binding, hashlib.sha256(result).hexdigest())
        signed(receipts / (run_id + ".json"), ordinary_receipt, receipts / (run_id + ".sig"),
               "observer", ABSENCE_NAMESPACE)

        rows = {name: {"exit_code": 0, "outcome": "pass"} for name in sorted(FAULT_ONLY_CASES)}
        shared, report, reference, parent_view, child_view = paired_records(self.binding, rows)
        self.enterContext(patch("fault_observations.validate_job_denial_comparison",
                                partial(validate_job_denial_comparison, trusted_child_observations=child_view)))
        self.enterContext(patch("fault_observations.validate_job_denial_pair",
                                partial(validate_job_denial_pair, trusted_parent_observations=parent_view,
                                        trusted_child_observations=child_view)))

        def sign_package(directory, inputs, case_rows, report_bytes):
            plan = VERIFY["encode"]({"contract": PLAN_CONTRACT, **inputs, "cases": sorted(case_rows)})
            digest = hashlib.sha256(report_bytes).hexdigest()
            for name, record, role, namespace in (
                ("plan", plan, "owner", PLAN_NAMESPACE),
                ("report", report_bytes, "controller", REPORT_NAMESPACE),
                ("absence", absence_record(inputs["child_binding"], digest), "observer", ABSENCE_NAMESPACE),
            ):
                signed(directory / (name + ".json"), record, directory / (name + ".json.sig"), role, namespace)
            return digest

        report_digest = sign_package(package, shared, rows, report)
        signed(publication / (RECORD_STEM + ".json"), fault_provenance(self.binding, result, report),
               publication / (RECORD_STEM + ".sig"), "controller", NAMESPACE)

        observations = stopped / "observations.json"
        observed = VERIFY["parse"](observations.read_bytes())
        observed["reference"].update(reference)
        observed["reference"]["fault_guest"] = {"report_sha256": report_digest, "cases": sorted(rows)}
        observations.write_bytes(VERIFY["encode"](observed))
        paths = (publication, receipts, signers)
        self.verify(stopped_disk=stopped, publication=paths, owner_approval=owner_approval)
        recovered_receipt = receipts / (run_id + ".json")
        recovered_signature = receipts / (run_id + ".sig")
        recovery = (publication, recovered_receipt, recovered_signature, signers)
        recovered = subprocess.run(
            ["/usr/bin/python3", "-B", HERE / "verify-review-inputs.py", self.checkout, self.archive, approval,
             "--recovered-absence-copy", *recovery], capture_output=True, text=True, check=True,
        )
        self.assertIn("cleanup bound to the exact signed ordinary result", recovered.stdout)
        self.verify(recovered_absence=recovery, fault_package=(package, signers))
        self.verify(stopped_disk=stopped, recovered_absence=recovery, fault_package=(package, signers))
        with self.assertRaisesRegex(ValueError, "outside publication review"):
            self.verify(publication=paths, recovered_absence=recovery)
        signed(recovered_receipt, absence_record(self.binding, None), recovered_signature, "observer", ABSENCE_NAMESPACE)
        with self.assertRaisesRegex(ValueError, "differs from the expected attempt and evidence digest"):
            self.verify(recovered_absence=recovery)
        signed(recovered_receipt, ordinary_receipt, recovered_signature, "controller", ABSENCE_NAMESPACE)
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify(recovered_absence=recovery)
        signed(recovered_receipt, ordinary_receipt, recovered_signature, "observer", ABSENCE_NAMESPACE)
        signed(publication / "result.json", result, publication / "result.sig", "owner", "writ-m5a12-results-v1")
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify(recovered_absence=recovery)
        signed(publication / "result.json", result, publication / "result.sig",
               "controller", "writ-m5a12-results-v1")
        cli = ["/usr/bin/python3", "-B", HERE / "verify-review-inputs.py", self.checkout, self.archive, approval]
        refused = subprocess.run([*cli, "--stopped-disk", stopped, "--fault-package-copy", package, signers],
                                 capture_output=True, text=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("lacks independently verified", refused.stderr)

        # Exercise the unmodified CLI with a signed descriptor-only child package.
        # The full job-denial observer facts above are available only to the in-process checks.
        fd_package = stopped.parent / "descriptor-package"
        fd_package.mkdir()
        fd_rows = {"P-FD-CONTROL": rows["P-FD-CONTROL"]}
        fd_child = shared["child_binding"] | {"run_id": "e" * 64}
        fd_inputs = shared | {"child_binding": fd_child}
        fd_record = fd_control(self.binding, fd_child, shared["artifacts"])
        fd_report = VERIFY["encode"]({"contract": MEASURED_CONTRACT, **fd_inputs, "results": fd_rows,
                                       "observations": {"P-FD-CONTROL": fd_record}})
        fd_digest = sign_package(fd_package, fd_inputs, fd_rows, fd_report)
        fd_disk = stopped.parent / "descriptor-stopped-disk"
        fd_disk.mkdir()
        fd_stopped = {"binding": self.binding, "results": fd_rows | {"P-FD-POSITIVE": {"outcome": "pass", "exit_code": 0}}}
        fd_reference = {"job_descriptors": reference["job_descriptors"],
                        "fault_guest": {"report_sha256": fd_digest, "cases": sorted(fd_rows)}}
        (fd_disk / "stopped-disk-result.json").write_bytes(VERIFY["encode"](fd_stopped))
        (fd_disk / "observations.json").write_bytes(VERIFY["encode"](
            {"binding": self.binding, "reference": fd_reference, "desktop": {}, "deployment": {}}))
        reviewed = subprocess.run([*cli, "--incomplete-stopped-disk", fd_disk,
                                   "--fault-package-copy", fd_package, signers],
                                  capture_output=True, text=True, check=True)
        self.assertIn("fault claims match the authenticated child report and absence receipt", reviewed.stdout)
        with self.assertRaisesRegex(ValueError, "standalone child package"):
            self.verify(publication=paths, fault_package=(package, signers))

        result_path = stopped / "stopped-disk-result.json"
        incomplete = VERIFY["parse"](result)
        del incomplete["results"]["BROKER-CRASH"]
        result_path.write_bytes(VERIFY["encode"](incomplete))
        broker_summary = stopped / "broker-crash.json"
        original_summary = broker_summary.read_bytes()
        broker_summary.unlink()
        incomplete_receipt = stopped.parent / "incomplete-receipt.json"
        incomplete_signature = incomplete_receipt.with_suffix(".sig")
        absence = (incomplete_receipt, incomplete_signature, signers / "observer.allowed")
        signed(incomplete_receipt, absence_record(self.binding, None), incomplete_signature,
               "observer", ABSENCE_NAMESPACE)
        reviewed = subprocess.run(
            ["/usr/bin/python3", "-B", HERE / "verify-review-inputs.py", self.checkout, self.archive, approval,
             "--fault-package-copy", fd_package, signers, "--incomplete-absence-copy", *absence],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("authenticated child report and absence receipt match the approved child plan", reviewed.stdout)
        self.assertIn("ordinary absence receipt authenticates cleanup", reviewed.stdout)
        self.assertNotIn("Unreported rows", reviewed.stdout)
        with self.assertRaises(ValueError):
            self.verify({"run_id": "0" * 64}, fault_package=(package, signers))
        with self.assertRaisesRegex(ValueError, "differs from the expected attempt and evidence digest"):
            self.verify({"run_id": "0" * 64}, incomplete_absence=absence)
        self.assertEqual(self.verify(incomplete_stopped_disk=stopped, fault_package=(package, signers),
                                     incomplete_absence=absence),
                         ["BROKER-CRASH"])
        reviewed = subprocess.run(
            ["/usr/bin/python3", "-B", HERE / "verify-review-inputs.py", self.checkout, self.archive, approval,
             "--incomplete-stopped-disk", fd_disk, "--fault-package-copy", fd_package, signers,
             "--incomplete-absence-copy", *absence],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("fault claims match the authenticated child report and absence receipt", reviewed.stdout)
        self.assertIn("ordinary absence receipt authenticates cleanup", reviewed.stdout)
        signed(incomplete_receipt, absence_record(self.binding, None), incomplete_signature,
               "controller", ABSENCE_NAMESPACE)
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify(incomplete_stopped_disk=stopped, incomplete_absence=absence)
        signed(incomplete_receipt, ordinary_receipt, incomplete_signature, "observer", ABSENCE_NAMESPACE)
        with self.assertRaisesRegex(ValueError, "differs from the expected attempt and evidence digest"):
            self.verify(incomplete_stopped_disk=stopped, incomplete_absence=absence)
        del incomplete["results"][next(iter(rows))]
        result_path.write_bytes(VERIFY["encode"](incomplete))
        deployment = observed["deployment"]
        observed["deployment"] = {}
        observations.write_bytes(VERIFY["encode"](observed))
        with self.assertRaisesRegex(ValueError, "differs from independently verified fault evidence"):
            self.verify(incomplete_stopped_disk=stopped, fault_package=(package, signers))
        result_path.write_bytes(result)
        broker_summary.write_bytes(original_summary)
        observed["deployment"] = deployment
        with self.assertRaisesRegex(ValueError, "incomplete absence copy cannot be combined"):
            self.verify(stopped_disk=stopped, incomplete_absence=absence)

        observed["reference"]["fault_guest"]["report_sha256"] = "0" * 64
        observations.write_bytes(VERIFY["encode"](observed))
        with self.assertRaisesRegex(ValueError, "differs from independently verified fault evidence"):
            self.verify(stopped_disk=stopped, publication=paths, owner_approval=owner_approval)
        with self.assertRaisesRegex(ValueError, "differs from independently verified fault evidence"):
            self.verify(stopped_disk=stopped, fault_package=(package, signers))

        signed(receipts / (run_id + ".json"), ordinary_receipt, receipts / (run_id + ".sig"),
               "controller", ABSENCE_NAMESPACE)
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify(publication=paths)

    def test_reviews_complete_stopped_disk_records_without_host_access(self):
        evidence = self.stopped_disk_records()
        self.verify(stopped_disk=evidence)
        proof = evidence / "observations.json"
        observations = json.loads(proof.read_bytes())
        observations["deployment"]["probes"].pop()
        proof.write_bytes(VERIFY["encode"](observations))
        with self.assertRaisesRegex(ValueError, "invalid deployment proof"):
            self.verify(stopped_disk=evidence)

    def test_incomplete_stopped_disk_review_lists_missing_rows_without_awarding_a_gate(self):
        evidence = self.stopped_disk_records()
        result_path = evidence / "stopped-disk-result.json"
        observations_path = evidence / "observations.json"
        result = json.loads(result_path.read_bytes())
        observations = json.loads(observations_path.read_bytes())
        with self.assertRaisesRegex(ValueError, "strict subset"):
            self.verify(incomplete_stopped_disk=evidence)

        del result["results"]["BROKER-CRASH"]
        result_path.write_bytes(VERIFY["encode"](result))
        (evidence / "broker-crash.json").unlink()
        self.assertEqual(self.verify(incomplete_stopped_disk=evidence), ["BROKER-CRASH"])
        inventory = evidence.parent / "input-digests.json"
        expected = {"binding": self.binding,
                    "protected_input_sha256": observations["deployment"]["protected_input_sha256"].copy()}
        inventory.write_bytes(VERIFY["encode"](expected))
        self.assertEqual(self.verify(incomplete_stopped_disk=evidence, expected_deployment_inputs=inventory),
                         ["BROKER-CRASH"])
        expected["protected_input_sha256"]["/etc/writ/runner-settings.json"] = "e" * 64
        inventory.write_bytes(VERIFY["encode"](expected))
        with self.assertRaisesRegex(ValueError, "differ from the independent digest inventory"):
            self.verify(incomplete_stopped_disk=evidence, expected_deployment_inputs=inventory)
        with self.assertRaisesRegex(ValueError, "incomplete or unsuccessful matrix"):
            self.verify(stopped_disk=evidence)
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            self.verify(incomplete_stopped_disk=evidence, publication=(None, None, None))

        del result["results"]["P-FD-CONTROL"]
        result_path.write_bytes(VERIFY["encode"](result))
        with self.assertRaisesRegex(ValueError, "precedes the complete readiness matrix"):
            self.verify(incomplete_stopped_disk=evidence)
        observations["deployment"] = {}
        observations_path.write_bytes(VERIFY["encode"](observations))
        self.assertEqual(self.verify(incomplete_stopped_disk=evidence), ["BROKER-CRASH", "P-FD-CONTROL"])
        with self.assertRaisesRegex(ValueError, "require a retained deployment proof"):
            self.verify(incomplete_stopped_disk=evidence, expected_deployment_inputs=inventory)
        binding = evidence.parent / "binding.json"
        binding.write_bytes(VERIFY["encode"](self.binding))
        reviewed = subprocess.run(
            ["/usr/bin/python3", "-B", HERE / "verify-review-inputs.py", self.checkout, self.archive, binding,
             "--incomplete-stopped-disk", evidence], capture_output=True, text=True, check=True,
        )
        self.assertIn("incomplete, unsigned stopped-disk records", reviewed.stdout)
        self.assertIn("Unreported rows: BROKER-CRASH, P-FD-CONTROL", reviewed.stdout)

        for name, row in (("EXTRA-ROW", {"outcome": "pass", "exit_code": 0}),
                          ("P-FD-CONTROL", {"outcome": "pass", "exit_code": False})):
            with self.subTest(name=name):
                result["results"][name] = row
                result_path.write_bytes(VERIFY["encode"](result))
                with self.assertRaisesRegex(ValueError, "strict subset"):
                    self.verify(incomplete_stopped_disk=evidence)
                del result["results"][name]

    def test_incomplete_broker_record_must_match_the_reported_row_and_binding(self):
        evidence = self.stopped_disk_records()
        result_path = evidence / "stopped-disk-result.json"
        summary = evidence / "broker-crash.json"
        result = json.loads(result_path.read_bytes())
        del result["results"]["SUPERVISOR-CRASH"]
        result_path.write_bytes(VERIFY["encode"](result))
        self.assertEqual(self.verify(incomplete_stopped_disk=evidence), ["SUPERVISOR-CRASH"])

        report = json.loads(summary.read_bytes())
        report["binding"]["run_id"] = "b" * 64
        summary.write_bytes(VERIFY["encode"](report))
        with self.assertRaisesRegex(ValueError, "broker observation differs"):
            self.verify(incomplete_stopped_disk=evidence)

        del result["results"]["BROKER-CRASH"]
        result_path.write_bytes(VERIFY["encode"](result))
        with self.assertRaisesRegex(ValueError, "retained broker observation has no matching stopped-disk result"):
            self.verify(incomplete_stopped_disk=evidence)

        summary.unlink()
        summary.symlink_to("missing-private-file.json")
        with self.assertRaisesRegex(ValueError, "retained broker observation has no matching stopped-disk result"):
            self.verify(incomplete_stopped_disk=evidence)

    def test_rejects_changed_deployment_digest_against_independent_inventory(self):
        evidence = self.stopped_disk_records()
        inventory = evidence.parent / "input-digests.json"
        expected = {"binding": self.binding,
                    "protected_input_sha256": dict.fromkeys(DEPLOYMENT_INPUT_PATHS, "b" * 64)}
        inventory.write_bytes(VERIFY["encode"](expected))
        with self.assertRaisesRegex(ValueError, "require stopped-disk records"):
            self.verify(expected_deployment_inputs=inventory)
        self.verify(stopped_disk=evidence, expected_deployment_inputs=inventory)

        proof = evidence / "observations.json"
        observations = json.loads(proof.read_bytes())
        observations["deployment"]["protected_input_sha256"]["/etc/writ/runner-settings.json"] = "e" * 64
        proof.write_bytes(VERIFY["encode"](observations))
        with self.assertRaisesRegex(ValueError, "differ from the independent digest inventory"):
            self.verify(stopped_disk=evidence, expected_deployment_inputs=inventory)

        expected["binding"] = self.binding | {"run_id": "f" * 64}
        inventory.write_bytes(VERIFY["encode"](expected))
        with self.assertRaisesRegex(ValueError, "expected deployment inputs differ"):
            self.verify(stopped_disk=evidence, expected_deployment_inputs=inventory)

    def test_compares_deployment_digests_to_independently_retained_inputs(self):
        evidence = self.stopped_disk_records()
        prepared = evidence.parent / "prepared"
        prepared.mkdir()
        proof = evidence / "observations.json"
        observations = VERIFY["parse"](proof.read_bytes())
        digests = observations["deployment"]["protected_input_sha256"]
        for path in DEPLOYMENT_INPUT_PATHS:
            raw = f"independent fixture for {path}\n".encode()
            (prepared / Path(path).name).write_bytes(raw)
            digests[path] = hashlib.sha256(raw).hexdigest()
        proof.write_bytes(VERIFY["encode"](observations))
        with self.assertRaisesRegex(ValueError, "require stopped-disk records"):
            self.verify(prepared_deployment_inputs=prepared)
        binding = evidence.parent / "binding.json"
        binding.write_bytes(VERIFY["encode"](self.binding))
        verified = subprocess.run(
            ["/usr/bin/python3", "-B", HERE / "verify-review-inputs.py", self.checkout, self.archive, binding,
             "--stopped-disk", evidence, "--prepared-deployment-inputs", prepared],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("match the independently retained input bytes", verified.stdout)

        settings = prepared / "runner-settings.json"
        settings.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "independent digest inventory: /etc/writ/runner-settings.json"):
            self.verify(stopped_disk=evidence, prepared_deployment_inputs=prepared)

        settings.unlink()
        with self.assertRaises(FileNotFoundError):
            self.verify(stopped_disk=evidence, prepared_deployment_inputs=prepared)

    def test_rejects_stopped_disk_summary_from_another_attempt(self):
        evidence = self.stopped_disk_records()
        summary = evidence / "broker-crash.json"
        report = json.loads(summary.read_bytes())
        report["binding"]["run_id"] = "b" * 64
        summary.write_bytes(VERIFY["encode"](report))
        with self.assertRaisesRegex(ValueError, "broker observation differs"):
            self.verify(stopped_disk=evidence)

    def test_verifies_exact_archive_and_optional_image_without_using_worktree(self):
        (self.checkout / MANIFEST).write_text("local changes")
        (self.checkout / "private-fixture").write_text("untracked")
        self.verify()
        self.verify(image=self.image)
        self.image.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "image digest"):
            self.verify(image=self.image)

    def test_rejects_nonregular_and_changing_artifacts(self):
        pipe = self.checkout.parent / "artifact"
        os.mkfifo(pipe)
        with self.assertRaisesRegex(ValueError, "artifact must be a regular file"):
            self.verify(image=pipe)
        with self.assertRaisesRegex(ValueError, "artifact must be a regular file"):
            VERIFY["verify_inputs"](self.checkout, pipe, VERIFY["encode"](self.binding))

        real_digest = resolve_facts.stream_digest

        def digest_then_truncate(stream):
            checksum = real_digest(stream)
            self.image.write_bytes(b"truncated")
            return checksum

        with patch.object(resolve_facts, "stream_digest", digest_then_truncate):
            with self.assertRaisesRegex(ValueError, "artifact changed while hashing"):
                resolve_facts.digest(self.image)

    def test_rejects_reordered_merge_parents_or_wrong_archive_digest(self):
        with self.assertRaisesRegex(ValueError, "merge parents"):
            self.verify({"base_sha": self.binding["head_sha"], "head_sha": self.binding["base_sha"]})
        with self.assertRaisesRegex(ValueError, "bound digest"):
            self.verify({"source_archive_sha256": "d" * 64})
        with self.archive.open("ab") as stream:
            stream.write(b"trailing bytes")
        with self.assertRaisesRegex(ValueError, "canonical source archive|trusted checkout"):
            self.verify()

    def test_rejects_control_with_a_different_manifest(self):
        (self.checkout / MANIFEST).write_text("irrelevant manifest")
        self.git("add", MANIFEST)
        self.git("commit", "-qm", "different control")
        control = self.git("rev-parse", "HEAD").decode().strip()
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            self.verify({"control_sha": control})
