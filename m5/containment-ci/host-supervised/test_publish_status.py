import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from authority import absence_record, issue, open_ledger, reconcile_after_restart
from fault_evidence import FAULT_ONLY_CASES, MEASURED_CONTRACT, PLAN_CONTRACT
from fault_publication import PACKAGE_DIR, RECORD_STEM, fault_provenance
from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode
from publisher_identity import PERMISSIONS, SLUG, GitHubError, app_jwt
from publish_status import CONTEXT, publish, recover
from watchdog import reconcile
from trial_measurement import KEY_ARTIFACT
from measurement_fixture import measured_fixture
from session_evidence_fixtures import admission_session, desktop_session
from test_descriptor_evidence import fd_control, fd_trial
from test_job_denial_evidence import comparison_fixture, observer_fixtures, ordinary_fixture


def paired_records(binding, rows, directory):
    child = {**binding, "run_id": "f" * 64, "image_sha256": "d" * 64,
             "issued": binding["issued"] + 1, "expires": binding["expires"] + 1}
    artifacts = dict(zip(("writ-job-launcher", "writ-cgroup-exec", "faults/writ-job-launcher",
                          "faults/writ-cgroup-exec"), [char * 64 for char in "cdef"], strict=True))
    fd_ordinary = fd_trial(binding, artifacts)
    fd_status = measured_fixture(directory, binding, child, "P-FD-POSITIVE", fd_ordinary.pop("status_comparison"))
    artifacts[KEY_ARTIFACT] = hashlib.sha256(fd_status["public_key"].encode()).hexdigest()
    shared = {"parent_binding": binding, "child_binding": child, "artifacts": artifacts}
    ordinary = ordinary_fixture(binding, artifacts)
    control = comparison_fixture(binding, child, artifacts)
    parent_view, child_view = observer_fixtures(binding, child, artifacts, ordinary, control)
    observations = {case: {"fixture": True} for case in rows}
    observations["P-JOB-DENY-CONTROL"] = {"primary": control, "measurement": measured_fixture(
        directory, binding, child, "P-JOB-DENY-CONTROL", child_view)}
    observations["P-FD-CONTROL"] = measured_fixture(directory, binding, child, "P-FD-CONTROL",
                                                    fd_control(binding, child, artifacts))
    report = encode({"contract": MEASURED_CONTRACT, **shared, "results": rows, "observations": observations})
    reference = {"job_descriptors": {"primary": fd_ordinary, "measurement": fd_status},
                 "job_denial_ordinary": {"primary": ordinary, "measurement": measured_fixture(
                     directory, binding, child, "P-JOB-DENY-POSITIVE", parent_view)}}
    root, admission, overflow = admission_session(binding, artifacts)
    admission["overflow_measurement"] = measured_fixture(directory, binding, child, "P-LAUNCHER-ADMIT-POSITIVE", overflow)
    reference.update(launcher_admission=admission, launcher_root_peer=root)
    desktop, lifetime = desktop_session(binding)
    desktop["lifetime_measurement"] = measured_fixture(directory, binding, child, "P-AGENT-DESKTOP-POSITIVE", lifetime)
    return shared, report, reference, desktop


class PublicationTest(unittest.TestCase):
    def setUp(self):
        self.db = open_ledger(":memory:")
        self.addCleanup(self.db.close)
        facts = {key: "a" * length for key, length in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=3, manifest_sha256=MANIFEST,
                     base_sha="b" * 40, head_sha="c" * 40)
        self.binding = json.loads(issue(self.db, facts, now=100))
        self.run_id = self.binding["run_id"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root = root
        evidence = root / "evidence" / self.run_id
        evidence.mkdir(parents=True, mode=0o750)
        self.enterContext(patch("fault_publication.ROOT_UID", os.getuid()))
        self.enterContext(patch("controller.CONTROLLER_UID", os.getuid()))
        self.enterContext(patch("controller.pwd.getpwnam", return_value=SimpleNamespace(pw_uid=os.getuid())))
        patcher = patch.multiple("publish_status", STATE=root, CONFIG=root, RECEIPTS=root)
        patcher.start()
        self.addCleanup(patcher.stop)
        manifest = Path(__file__).with_name("required-results.json")
        rows = {name: {"outcome": "pass", "exit_code": 0} for name in json.loads(manifest.read_bytes())}
        raw = encode({"binding": self.binding, "results": rows})
        digest = hashlib.sha256(raw).hexdigest()
        self.receipt = root / (self.run_id + ".json")
        self.signed_file(root, evidence / "result.json", evidence / "result.sig", raw, "controller", "results")
        self.signed_file(root, self.receipt, root / (self.run_id + ".sig"),
                         absence_record(self.binding, digest), "observer", "absence")
        self.write_fault_package(evidence, raw, rows)
        self.db.execute("UPDATE attempts SET state='eligible', evidence_sha256=?", (digest,))
        self.stale = False
        self.statuses = [{"context": CONTEXT, "state": "pending", "description": "M5a-12 " + self.run_id,
                          "creator": {"login": SLUG + "[bot]"}}]
        self.db.execute("INSERT INTO pending_status VALUES (?)", (self.run_id,))
        self.app = {"slug": SLUG, "owner": {"login": "infinri"}, "html_url": "https://github.com/apps/" + SLUG,
                    "id": 88, "permissions": PERMISSIONS, "events": []}
        self.install = {"id": 9, "app_id": 88, "account": {"login": "infinri"},
                        "permissions": PERMISSIONS, "repository_selection": "selected", "suspended_at": None}

    def signed_file(self, root, payload, signature, raw, role, purpose):
        key = root / role
        if not key.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        (root / (role + ".allowed")).write_text(role + " " + key.with_suffix(".pub").read_text())
        payload.write_bytes(raw)
        signature.write_bytes(subprocess.check_output(
            ["ssh-keygen", "-Y", "sign", "-f", key, "-n", f"writ-m5a12-{purpose}-v1"],
            input=raw, stderr=subprocess.DEVNULL))
        payload.chmod(0o640)
        signature.chmod(0o640)

    def write_fault_package(self, evidence, result, rows):
        shared, report, _, _ = paired_records(self.binding, {case: rows[case] for case in FAULT_ONLY_CASES}, self.root)
        plan = encode({"contract": PLAN_CONTRACT, **shared, "cases": sorted(FAULT_ONLY_CASES)})
        receipt = absence_record(shared["child_binding"], hashlib.sha256(report).hexdigest())
        self.fault_package = evidence / PACKAGE_DIR
        self.fault_package.mkdir(mode=0o750)
        for name, raw, role, purpose in (
            ("plan", plan, "owner", "fault-plan"),
            ("report", report, "controller", "fault-results"),
            ("absence", receipt, "observer", "absence"),
        ):
            self.signed_file(self.root, self.fault_package / (name + ".json"),
                             self.fault_package / (name + ".json.sig"), raw, role, purpose)
        self.signed_file(self.root, evidence / (RECORD_STEM + ".json"), evidence / (RECORD_STEM + ".sig"),
                         fault_provenance(self.binding, result, report), "controller", "fault-provenance")

    def test_offline_copy_authenticates_bound_result_and_cleanup(self):
        reviewer = Path(__file__).parents[1] / "development" / "verify-review-inputs.py"
        verify_copy = runpy.run_path(str(reviewer))["verify_publication_copy"]
        evidence = self.fault_package.parent
        manifest = Path(__file__).with_name("required-results.json").read_bytes()
        inputs = (evidence, self.root, self.root, self.binding, manifest)

        result, report, rows = verify_copy(*inputs)
        self.assertEqual(result, (evidence / "result.json").read_bytes())
        self.assertEqual(report, (self.fault_package / "report.json").read_bytes())
        self.assertEqual(rows.keys(), FAULT_ONLY_CASES)

        digest = hashlib.sha256(result).hexdigest()
        child = self.binding | {"run_id": "0" * 64}
        signature = self.receipt.with_suffix(".sig")
        self.signed_file(self.root, self.receipt, signature, absence_record(child, digest),
                         "observer", "absence")
        with self.assertRaisesRegex(ValueError, "ordinary absence receipt differs"):
            verify_copy(*inputs)

        self.signed_file(self.root, self.receipt, signature, absence_record(self.binding, digest),
                         "controller", "absence")
        with self.assertRaises(subprocess.CalledProcessError):
            verify_copy(*inputs)

    def request(self, method, path, token, body=None):
        if path == "/app":
            self.assertEqual(token, "dummy-jwt")
            return self.app
        if path == f"/repos/{REPO}/installation":
            return self.install
        if path == "/app/installations/9/access_tokens":
            self.assertEqual(token, "dummy-jwt")
            return {"token": next(iter(json.loads(body)["permissions"]))}
        if path == "/installation/repositories?per_page=2":
            self.assertEqual(token, "metadata")
            return {"total_count": 1, "repositories": [{"full_name": REPO}]}
        if path == "/installation/token":
            self.assertIn(token, {"metadata", "statuses"})
            self.assertEqual(method, "DELETE")
            return None
        sha = self.binding["source_sha"]
        if path == f"/repos/{REPO}/pulls/3":
            return {"state": "open", "draft": False, "merge_commit_sha": sha,
                    "base": {"ref": REF.removeprefix("refs/heads/"), "repo": {"full_name": REPO},
                             "sha": self.binding["base_sha"]},
                    "head": {"repo": {"full_name": REPO},
                             "sha": "f" * 40 if self.stale else self.binding["head_sha"]}}
        if path == f"/repos/{REPO}/commits/{sha}":
            return {"sha": sha, "parents": [{"sha": self.binding[key]} for key in ("base_sha", "head_sha")]}
        self.assertEqual(token, "statuses")
        if path == f"/repos/{REPO}/commits/{sha}/status?per_page=100":
            return {"statuses": self.statuses[-1:]}
        self.assertEqual((method, path), ("POST", f"/repos/{REPO}/statuses/{sha}"))
        status = dict(json.loads(body), creator={"login": SLUG + "[bot]"})
        self.statuses.append(status)
        return status

    def publish(self, now=102, app=88, request=None, state="success"):
        return publish(self.db, self.run_id, "dummy-jwt", app,
                       request=request or self.request, clock=lambda: now, state=state)

    def test_exact_sha_and_app_bound_status(self):
        self.assertEqual(self.publish()["sha"], self.binding["source_sha"])
        self.assertEqual(self.statuses[0]["context"], CONTEXT)
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(len(self.statuses), 2)

    def test_publisher_refuses_signed_guest_claim_without_independent_measurement(self):
        record = json.loads((self.fault_package / "report.json").read_bytes())
        measurement = record["observations"]["P-JOB-DENY-CONTROL"].pop("measurement")
        self.assertTrue(measurement)
        self.resign_child(record)
        with (patch.object(self, "request", side_effect=AssertionError("unexpected API request")),
              self.assertRaisesRegex(ValueError, "lacks independently verified")):
            self.publish()
        self.assertEqual([s["state"] for s in self.statuses], ["pending"])

    def resign_child(self, record):
        package = self.fault_package
        evidence = package.parent
        result = (evidence / "result.json").read_bytes()
        raw = encode(record)
        self.signed_file(self.root, package / "report.json", package / "report.json.sig", raw,
                         "controller", "fault-results")
        self.signed_file(self.root, package / "absence.json", package / "absence.json.sig",
                         absence_record(record["child_binding"], hashlib.sha256(raw).hexdigest()), "observer", "absence")
        self.signed_file(self.root, evidence / (RECORD_STEM + ".json"), evidence / (RECORD_STEM + ".sig"),
                         fault_provenance(self.binding, result, raw), "controller", "fault-provenance")

    def test_publisher_refuses_signed_control_with_no_descriptor_observation(self):
        record = json.loads((self.fault_package / "report.json").read_bytes())
        trial = record["observations"]["P-FD-CONTROL"]["statement"]["observation"]
        del trial["inherited"]["spawn_descriptor"]
        record["observations"]["P-FD-CONTROL"] = measured_fixture(
            self.root, self.binding, record["child_binding"], "P-FD-CONTROL", trial)
        self.resign_child(record)
        with (patch.object(self, "request", side_effect=AssertionError("unexpected API request")),
              self.assertRaisesRegex(ValueError, "incomplete descriptor control observations")):
            self.publish()
        self.assertEqual([s["state"] for s in self.statuses], ["pending"])

    def test_mismatched_observer_receipt_blocks_before_api(self):
        self.receipt.write_bytes(b"{}")
        with patch.object(self, "request", side_effect=AssertionError("unexpected API request")):
            with self.assertRaisesRegex(ValueError, "absence receipt differs"):
                self.publish()

    def test_missing_fault_observer_signature_blocks_before_api(self):
        (self.fault_package / "absence.json.sig").unlink()
        with patch.object(self, "request", side_effect=AssertionError("unexpected API request")):
            with self.assertRaisesRegex(ValueError, "fault package has missing"):
                self.publish()
        self.assertEqual([s["state"] for s in self.statuses], ["pending"])

    def test_wrong_app_stale_pr_and_expired_qualification(self):
        with self.assertRaisesRegex(ValueError, "configured ruleset"):
            self.publish(app=89)
        self.stale = True
        with self.assertRaisesRegex(ValueError, "PR changed"):
            self.publish()
        with self.assertRaisesRegex(ValueError, "not eligible"):
            self.publish(now=3100)
        self.assertEqual([s["state"] for s in self.statuses], ["pending"])

    def test_retry_after_response_lost(self):
        def lost_response(method, path, token, body=None):
            result = self.request(method, path, token, body)
            if method == "POST" and "/statuses/" in path:
                raise TimeoutError("response lost")
            return result

        with self.assertRaises(TimeoutError):
            self.publish(request=lost_response)
        self.publish()
        self.assertEqual(len(self.statuses), 2)

    def watchdog_cleanup(self):
        run = subprocess.run

        def observe_backend(argv, **options):
            if argv[0] == "/usr/bin/ssh-keygen":
                return run(argv, **options)
            return None

        with patch("watchdog.subprocess.run", side_effect=observe_backend) as backend:
            reconcile(self.db, self.root, self.root / "observer.allowed", self.root, now=3101)
            operations = [call.args[0] for call in backend.call_args_list if call.args[0][0] != "/usr/bin/ssh-keygen"]
            self.assertEqual(operations, [[self.root / verb, self.run_id] for verb in
                                         ("destroy-attempt", "request-absence-observation")])
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("failed",))

    def recover(self, request=None):
        return recover(self.db, self.run_id, "dummy-jwt", 88, request=request or self.request)

    def test_lost_success_response_recovered_after_controller_restart_and_watchdog(self):
        def lost_response(method, path, token, body=None):
            result = self.request(method, path, token, body)
            if method == "POST" and "/statuses/" in path:
                raise TimeoutError("response lost")
            return result

        with self.assertRaises(TimeoutError):
            self.publish(request=lost_response)
        reconcile_after_restart(self.db)
        with self.assertRaisesRegex(ValueError, "verified cleanup"):
            self.recover()
        self.watchdog_cleanup()
        # Even if the PR advances, only the bound old SHA is changed to failure.
        self.stale = True
        with self.assertRaises(TimeoutError):
            self.recover(request=lost_response)
        self.assertIsNotNone(self.db.execute("SELECT attempt_id FROM publication_intent").fetchone())
        self.assertEqual(self.recover()["state"], "failure")
        self.assertEqual([entry["state"] for entry in self.statuses], ["pending", "success", "failure"])
        self.assertIsNone(self.db.execute("SELECT attempt_id FROM publication_intent").fetchone())
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("failed",))

    def test_unconfirmed_write_and_obsolete_attempt_remain_fenced(self):
        def lost_write(method, path, token, body=None):
            if method == "POST" and "/statuses/" in path:
                raise TimeoutError("trustworthy readback unavailable")
            return self.request(method, path, token, body)

        with self.assertRaises(TimeoutError):
            self.publish(request=lost_write)
        self.watchdog_cleanup()
        with self.assertRaisesRegex(ValueError, "still unconfirmed"):
            self.recover()
        self.statuses[0].update(state="success", description="M5a-12 " + "f" * 64)
        with self.assertRaisesRegex(ValueError, "another attempt"):
            self.recover()
        self.assertEqual(len(self.statuses), 1)
        self.assertEqual(self.db.execute("SELECT attempt_id FROM publication_intent").fetchone(),
                         (self.run_id,))

    def test_recovery_of_lost_pending_ack_never_enables_execution(self):
        self.db.execute("UPDATE attempts SET state='admitted', evidence_sha256=NULL")
        self.db.execute("DELETE FROM pending_status")
        self.statuses.clear()
        self.signed_file(self.root, self.receipt, self.receipt.with_suffix(".sig"),
                         absence_record(self.binding, None), "observer", "absence")

        def lost_response(method, path, token, body=None):
            result = self.request(method, path, token, body)
            if method == "POST" and "/statuses/" in path:
                raise TimeoutError("pending response lost")
            return result

        with self.assertRaises(TimeoutError):
            self.publish(state="pending", request=lost_response)
        self.watchdog_cleanup()
        self.assertEqual(self.recover()["state"], "failure")
        self.assertEqual([entry["state"] for entry in self.statuses], ["pending", "failure"])
        self.assertIsNone(self.db.execute("SELECT attempt_id FROM pending_status").fetchone())

    def test_definitive_remote_rejection_clears_only_its_unsent_intent(self):
        def refused(method, path, token, body=None):
            if method == "POST" and "/statuses/" in path:
                raise GitHubError(422, method, path)
            return self.request(method, path, token, body)

        with self.assertRaises(GitHubError):
            self.publish(request=refused)
        self.assertIsNone(self.db.execute("SELECT attempt_id FROM publication_intent").fetchone())
        self.assertEqual([entry["state"] for entry in self.statuses], ["pending"])
        self.assertEqual(self.publish()["state"], "success")

    def test_expired_readback_cannot_commit_success_acknowledgement(self):
        now = iter((102, 102, 102, 3100))
        with self.assertRaisesRegex(ValueError, "expired before acknowledgement"):
            publish(self.db, self.run_id, "dummy-jwt", 88, request=self.request, clock=now.__next__)
        self.assertEqual(self.statuses[-1]["state"], "success")
        self.assertEqual(self.db.execute("SELECT state FROM attempts").fetchone(), ("eligible",))
        self.assertEqual(self.db.execute("SELECT status FROM publication_intent").fetchone(), ("success",))

    def test_pending_replaces_prior_success_and_is_acknowledged_once(self):
        self.db.execute("UPDATE attempts SET state='admitted'")
        self.db.execute("DELETE FROM pending_status")
        self.statuses[0].update(state="success", description="prior attempt")
        self.publish(state="pending")
        self.publish(state="pending")
        self.assertEqual([s["state"] for s in self.statuses], ["success", "pending"])
        self.assertEqual(self.db.execute("SELECT attempt_id FROM pending_status").fetchone(), (self.run_id,))

    def test_pending_response_without_readback_keeps_admission_fenced(self):
        self.db.execute("UPDATE attempts SET state='admitted'")
        self.db.execute("DELETE FROM pending_status")
        self.statuses.clear()

        def delayed_readback(method, path, token, body=None):
            if method == "GET" and "/status?" in path:
                return {"statuses": []}
            return self.request(method, path, token, body)

        with self.assertRaisesRegex(ValueError, "acknowledged by remote readback"):
            self.publish(state="pending", request=delayed_readback)
        self.assertIsNone(self.db.execute("SELECT attempt_id FROM pending_status").fetchone())
        self.assertEqual(self.db.execute("SELECT attempt_id, status FROM publication_intent").fetchone(),
                         (self.run_id, "pending"))
        self.publish(state="pending")
        self.assertEqual(len(self.statuses), 1)
        self.assertEqual(self.db.execute("SELECT attempt_id FROM pending_status").fetchone(), (self.run_id,))

    def test_newer_remote_fence_blocks_obsolete_success(self):
        self.statuses[0]["description"] = "M5a-12 " + "f" * 64
        with self.assertRaisesRegex(ValueError, "different attempt"):
            self.publish()
        self.assertEqual(len(self.statuses), 1)

    def test_failed_attempt_cannot_replace_a_newer_pending(self):
        self.db.execute("UPDATE attempts SET state='failed'")
        self.statuses[0]["description"] = "M5a-12 " + "f" * 64
        with self.assertRaisesRegex(ValueError, "different attempt"):
            self.publish(state="failure", now=3100)
        self.statuses[0]["description"] = "M5a-12 " + self.run_id
        self.publish(state="failure", now=3100)
        self.assertEqual(self.statuses[-1]["state"], "failure")

    def test_dummy_key_signs_jwt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "publisher-client-id").write_text("dummy-client")
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-out", root / "publisher.pem"],
                           capture_output=True, check=True)
            with patch("publisher_identity.time.time", return_value=1000):
                header, claims, signature = app_jwt(root).split(".")
            self.assertTrue(header and claims and signature)
