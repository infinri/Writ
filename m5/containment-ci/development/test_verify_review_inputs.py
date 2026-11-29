"""Exercise offline input reproduction using an isolated synthetic Git repository."""

import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
VERIFY = runpy.run_path(str(HERE / "verify-review-inputs.py"))
MANIFEST = VERIFY["MANIFEST_PATH"]

from gate_evidence import DEPLOYMENT_INPUT_PATHS, readiness_probes  # noqa: E402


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

    def verify(self, changes=None, *, image=None, stopped_disk=None, expected_deployment_inputs=None):
        binding = VERIFY["encode"](self.binding | (changes or {}))
        return VERIFY["verify_inputs"](
            self.checkout, self.archive, binding, image, stopped_disk=stopped_disk,
            expected_deployment_inputs=expected_deployment_inputs,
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

    def test_reviews_complete_stopped_disk_records_without_host_access(self):
        evidence = self.stopped_disk_records()
        self.verify(stopped_disk=evidence)
        proof = evidence / "observations.json"
        observations = json.loads(proof.read_bytes())
        observations["deployment"]["probes"].pop()
        proof.write_bytes(VERIFY["encode"](observations))
        with self.assertRaisesRegex(ValueError, "invalid deployment proof"):
            self.verify(stopped_disk=evidence)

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
