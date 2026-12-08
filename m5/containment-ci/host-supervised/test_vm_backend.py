from contextlib import closing
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from authority import issue, open_ledger, verify_signature
from fault_evidence import FAULT_ONLY_CASES
from gate_evidence import CASES, DEPLOYMENT_INPUT_PATHS, DIGESTS, MANIFEST, REF, REPO, encode, readiness_probes
from resolve_facts import verify_archive
import vm_backend as backend
from job_denial_evidence import validate_job_denial_pair
from test_publish_status import paired_records


class BackendTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        db = open_ledger(self.root / "controller.sqlite")
        self.addCleanup(db.close)
        facts = {name: "a" * size for name, size in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=1, manifest_sha256=MANIFEST)
        self.binding = json.loads(issue(db, facts))
        self.run_id = self.binding["run_id"]
        db.execute("UPDATE attempts SET state='recovering' WHERE id=?", (self.run_id,))
        self.work = self.root / self.run_id
        self.props = patch.multiple(backend, STATE=self.root, ROOT=self.root, CGROUP=self.root / "system.slice")
        self.props.start()
        self.addCleanup(self.props.stop)
        (self.root / "cgroup.controllers").touch()
        owner_paths = patch.object(backend, "owner_record_path",
                                   side_effect=lambda run_id, suffix: self.root / (run_id + suffix))
        owner_paths.start()
        self.addCleanup(owner_paths.stop)
        backend.CGROUP.mkdir()
        inventory = patch.object(backend, "inventory_root")
        inventory.start()
        self.addCleanup(inventory.stop)

    def test_wrong_attempt_and_nonterminal_state_are_refused(self):
        with self.assertRaises(ValueError):
            backend.destroy("b" * 64)
        with self.assertRaises(ValueError):
            backend.execute(self.run_id)
        with self.assertRaises(ValueError):
            backend.destroy("../../ unrelated")

    def test_owner_approval_precedes_input_processing(self):
        with patch.object(backend, "row", return_value=(self.binding, time.time() + 60, None)), \
                patch.object(backend, "verify_owner_launch", side_effect=ValueError("owner approval required")), \
                patch.object(backend, "trusted_input") as input_check, patch.object(backend, "run") as command:
            with self.assertRaisesRegex(ValueError, "owner approval required"):
                backend.execute(self.run_id)
            input_check.assert_not_called()
            command.assert_not_called()
        self.assertFalse(self.work.exists())

    def test_launch_does_not_claim_preexisting_work_path(self):
        self.work.mkdir()
        self.addCleanup(self.work.rmdir)
        revision = self.binding["control_sha"].encode("ascii")
        with (patch.object(backend, "row", return_value=(self.binding, time.time() + 60, None)),
              patch.object(backend, "verify_owner_launch"),
              patch.object(backend, "trusted_input", side_effect=lambda path, _digest: path),
              patch.object(backend, "check_archive"),
              patch.object(backend, "bounded", return_value=revision),
              patch.object(backend, "claim_owner_launch") as claim,
              patch.object(backend, "run", return_value=subprocess.CompletedProcess([], 0, b"{}", b""))):
            with self.assertRaisesRegex(ValueError, "already acquired"):
                backend.execute(self.run_id)
        claim.assert_not_called()
        self.assertTrue(self.work.is_dir())

    def test_unmarked_empty_work_requires_protected_claim_before_removal(self):
        self.work.mkdir()
        claim = self.root / "claim"
        original_stat = os.stat

        def root_stat(path, *, follow_symlinks=True):
            values = list(original_stat(path, follow_symlinks=follow_symlinks))
            if path in {self.work, claim}:
                values[4] = 0
            return os.stat_result(values)

        with (patch.object(backend, "properties", return_value=None),
              patch.object(backend, "verify_owner_launch") as verify,
              patch.object(backend, "owner_record_path",
                           side_effect=lambda run_id, suffix: claim if suffix == ".launched"
                           else self.root / (run_id + suffix)),
              patch.object(Path, "stat", autospec=True, side_effect=root_stat),
              patch.object(Path, "lstat", autospec=True,
                           side_effect=lambda path: root_stat(path, follow_symlinks=False))):
            with self.assertRaises(FileNotFoundError):
                backend.destroy(self.run_id)
            self.assertTrue(self.work.is_dir())
            claim.touch(mode=0o600)
            claim.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "protected launch claim"):
                backend.destroy(self.run_id)
            self.assertTrue(self.work.is_dir())
            claim.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "protected launch claim"):
                backend.destroy(self.run_id)
            self.assertTrue(self.work.is_dir())
            claim.write_bytes(backend.LAUNCH_CLAIM)
            backend.destroy(self.run_id)
            self.assertEqual(verify.call_count, 4)
        self.assertFalse(self.work.exists())

    def test_cleanup_of_interrupted_marker_requires_claim_and_no_resources(self):
        self.work.mkdir()
        marker = self.work / "attempt.json"
        marker.write_bytes(encode(self.binding)[:15])
        claim = self.root / "claim"
        claim.touch(mode=0o600)
        overlay = self.work / "guest.qcow2"
        overlay.touch()
        real_stat = os.stat

        def root_stat(path, *, follow_symlinks=True):
            values = list(real_stat(path, follow_symlinks=follow_symlinks))
            if path in {self.work, marker, claim}:
                values[4] = 0
            return os.stat_result(values)

        with (patch.object(backend, "properties", return_value=None),
              patch.object(backend, "verify_owner_launch") as verify,
              patch.object(backend, "owner_record_path",
                           side_effect=lambda run_id, suffix: claim if suffix == ".launched"
                           else self.root / (run_id + suffix)),
              patch.object(Path, "stat", autospec=True, side_effect=root_stat),
              patch.object(Path, "lstat", autospec=True,
                           side_effect=lambda path: root_stat(path, follow_symlinks=False))):
            with self.assertRaisesRegex(ValueError, "marker differs"):
                backend.destroy(self.run_id)
            verify.assert_not_called()
            overlay.unlink()
            claim.unlink()
            with self.assertRaises(FileNotFoundError):
                backend.destroy(self.run_id)
            self.assertTrue(marker.exists())
            claim.touch(mode=0o600)
            claim.write_bytes(backend.LAUNCH_CLAIM)
            backend.destroy(self.run_id)
        self.assertFalse(self.work.exists())

    def test_destroy_leaves_neighbor_and_evidence_alone(self):
        self.work.mkdir()
        marker = self.work / "attempt.json"
        marker.write_bytes(encode(self.binding))
        (self.work / "guest.qcow2").touch()
        historical = self.root / "historical"
        historical.mkdir()
        (historical / "guest.qcow2").touch()
        (self.work / "untrusted-link").symlink_to(historical, target_is_directory=True)
        owner = os.stat
        with patch.object(backend, "properties", return_value=None), patch.object(backend, "run") as command:
            if os.getuid() == 0:
                backend.destroy(self.run_id)
                self.assertFalse(self.work.exists())
            else:
                with patch.object(Path, "stat", autospec=True) as path_stat, \
                        patch.object(Path, "lstat", autospec=True) as path_lstat:
                    def root_stat(path, *, follow_symlinks=True):
                        result = list(owner(path, follow_symlinks=follow_symlinks))
                        if path in {self.work, marker}:
                            result[4] = 0
                        return os.stat_result(result)
                    path_stat.side_effect = root_stat
                    path_lstat.side_effect = lambda path: root_stat(path, follow_symlinks=False)
                    backend.destroy(self.run_id)
            command.assert_not_called()
        self.assertTrue((historical / "guest.qcow2").is_file())

    def test_observer_refuses_live_cgroup_and_remaining_storage(self):
        events = backend.CGROUP / backend.unit(self.run_id) / "cgroup.events"
        events.parent.mkdir(parents=True)
        events.write_text("populated 1\n")
        with patch.object(backend, "properties", return_value=None), patch.object(backend, "signed_output") as signer:
            with self.assertRaisesRegex(ValueError, "still contains processes"):
                backend.observe(self.run_id)
            events.write_text("populated 0\n")
            self.work.mkdir()
            with self.assertRaisesRegex(ValueError, "storage still exists"):
                backend.observe(self.run_id)
            self.work.rmdir()
            with patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(self.root)):
                backend.observe(self.run_id)
            signer.assert_called_once()
            self.assertEqual(json.loads(signer.call_args.args[2])["binding"], self.binding)

    def test_unrelated_unit_collision_is_rejected(self):
        result = subprocess.CompletedProcess([], 0, "LoadState=loaded\nDescription=unrelated\n", "")
        with patch.object(backend, "run", return_value=result) as command:
            with self.assertRaisesRegex(ValueError, "unknown unit"):
                backend.destroy(self.run_id)
            self.assertEqual(command.call_count, 1)

    def test_archive_is_bound_to_its_git_commit(self):
        repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", repo], check=True)
        (repo / "dummy").write_bytes(b"original payload\n")
        subprocess.run(["git", "-C", repo, "add", "dummy"], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=Dummy", "-c", "user.email=dummy@example.invalid",
                        "-c", "commit.gpgsign=false", "commit", "-qm", "dummy"], check=True)
        sha = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        archive = self.root / "source.tar"
        subprocess.run(["git", "-C", repo, "archive", "--format=tar", "-o", archive, sha], check=True)
        backend.check_archive(archive, sha)
        self.assertEqual(verify_archive(repo, archive, sha), backend.digest(archive))
        with self.assertRaisesRegex(ValueError, "commit differs"):
            backend.check_archive(archive, "b" * 40)
        archive.write_bytes(archive.read_bytes().replace(b"original payload\n", b"tampered payload\n"))
        backend.check_archive(archive, sha)
        with self.assertRaisesRegex(ValueError, "archive bytes differ"):
            verify_archive(repo, archive, sha)

    def test_fault_cleanup_targets_only_the_child_with_the_exact_claim(self):
        child = self.binding | {"run_id": "b" * 64, "image_sha256": "c" * 64}
        deadline = child["issued"] + backend.ATTEMPT_SECONDS
        db = open_ledger(self.root / "separate-fault.sqlite")
        with (patch.object(backend, "fault_ledger", return_value=db),
              patch.object(backend, "verify_owner_launch"),
              patch.object(backend, "read_fault_acquisition", return_value={"child": child}),
              patch.object(backend, "child_row", return_value=("fault-evidenced", deadline, "d" * 64)),
              patch.object(backend, "verify_protected_launch_claim") as claim,
              patch.object(backend, "destroy_resources") as destroy):
            backend.destroy_fault_child(self.run_id)
        claim.assert_called_once_with(child, deadline)
        destroy.assert_called_once_with(child, deadline)

    def test_finalize_reobserves_after_interrupted_receipt_write(self):
        child = self.binding | {"run_id": "b" * 64}
        receipt = self.root / (child["run_id"] + ".json")
        signature = receipt.with_suffix(".sig")
        signature.write_bytes(b"previous incomplete signature")
        db = open_ledger(self.root / "separate-fault.sqlite")

        def observe_independently(*args, **kwargs):
            receipt.write_bytes(b"observed")
            signature.write_bytes(b"fresh signature")

        with (patch.object(backend, "RECEIPTS", self.root),
              patch.object(backend, "fault_ledger", return_value=db),
              patch.object(backend, "fault_admission", return_value=(self.binding, None, None, child)),
              patch.object(backend, "fault_observation") as observation,
              patch.object(backend, "run", side_effect=observe_independently) as service,
              patch.object(backend, "finalize_fault_report") as finalize):
            backend.finalize_fault_child(self.run_id)
        observation.assert_called_once_with(db, child["run_id"])
        service.assert_called_once()
        self.assertEqual(finalize.call_args.args[1:], (b"observed", signature))

    def test_parent_observer_checks_linked_child_before_signing(self):
        (self.root / "fault-ledger").mkdir()
        child_id = "b" * 64
        db = open_ledger(self.root / "fault-ledger" / "fault-controller.sqlite")
        db.execute("CREATE TABLE fault_children (parent_id TEXT PRIMARY KEY, child_id TEXT UNIQUE)")
        db.execute("INSERT INTO fault_children VALUES(?,?)", (self.run_id, child_id))
        with (patch.object(backend, "fault_ledger", return_value=db),
              patch.object(backend, "observe_resources_absent",
                           side_effect=ValueError("fault child is still present")) as observed,
              patch.object(backend, "sign_observed_absence") as sign):
            with self.assertRaisesRegex(ValueError, "fault child is still present"):
                backend.observe(self.run_id)
        observed.assert_called_once_with(child_id)
        sign.assert_not_called()

    def test_fault_pending_gate_cannot_borrow_running_ordinary_admission(self):
        with closing(open_ledger(self.root / "controller.sqlite")) as db:
            db.execute("UPDATE attempts SET state='admitted' WHERE id=?", (self.run_id,))
            with self.assertRaisesRegex(ValueError, "acknowledged pending"):
                backend.check_fault_parent_pending(self.binding)
            db.execute("INSERT INTO pending_status(attempt_id) VALUES(?)", (self.run_id,))
            self.assertEqual(backend.check_fault_parent_pending(self.binding),
                             self.binding["issued"] + backend.ATTEMPT_SECONDS)
            db.execute("UPDATE attempts SET state='running' WHERE id=?", (self.run_id,))
            with self.assertRaisesRegex(ValueError, "acknowledged pending"):
                backend.check_fault_parent_pending(self.binding)

    def test_fault_admission_verifies_and_returns_captured_signature_bytes(self):
        child = self.binding | {"run_id": "e" * 64}
        plan = b"owner plan fixture"
        signature = b"owner signature fixture"
        with (patch.object(backend.os, "geteuid", return_value=0),
              patch.object(backend, "row", return_value=(self.binding, time.time() + 60, None)),
              patch.object(backend, "verify_owner_launch"), patch.object(backend, "properties", return_value={}),
              patch.object(backend, "private_directory"),
              patch.object(backend, "private_record", side_effect=[plan, signature]),
              patch.object(backend, "verify_fault_plan", return_value={"child_binding": child}) as verify,
              patch.object(backend, "verify_fault_acquisition")):
            self.assertEqual(backend.fault_admission(self.run_id), (self.binding, plan, signature, child))
        verify.assert_called_once_with(plan, signature, backend.CONFIG / "owner.allowed",
                                       parent_binding=self.binding)

    def test_fault_seed_starts_only_the_separately_approved_guest_unit(self):
        self.work.mkdir()
        archive = self.root / "source.tar"
        archive.write_bytes(b"reviewed source")
        plan = b"exact owner approved plan"

        def inspect_seed(argv, **kwargs):
            directory = Path(argv[-1])
            self.assertEqual((directory / "fault-plan.json").read_bytes(), plan)
            startup = (directory / "user-data").read_text()
            self.assertIn("writ-ci-fault-qualification.service", startup)
            self.assertNotIn("writ-ci-containment.service", startup)
            self.assertFalse((directory / "fault-report.json").exists())

        with patch.object(backend, "run", side_effect=inspect_seed), patch.object(backend, "share"):
            backend.seed(self.work, self.binding, archive, fault_plan=plan)
        with self.assertRaisesRegex(ValueError, "mutually exclusive"):
            backend.seed(self.work, self.binding, archive, fault_plan=plan, fault_report=b"another role")

    def test_fault_acquisition_is_durable_and_consumed_once(self):
        child = self.binding | {"run_id": "e" * 64, "image_sha256": "f" * 64}
        plan = b"exact plan"
        backend.publish_fault_acquisition(self.binding, plan, child)
        path = self.root / (self.run_id + ".fault-child")
        self.assertEqual(path.read_bytes(), encode(backend.fault_acquisition(self.binding, plan, child)))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ValueError, "already consumed"):
            backend.publish_fault_acquisition(self.binding, b"another plan", child)
        self.assertEqual(path.read_bytes(), encode(backend.fault_acquisition(self.binding, plan, child)))

    def test_seed_carries_only_the_verified_fault_report_bytes(self):
        self.work.mkdir()
        archive = self.root / "source.tar"
        archive.write_bytes(b"test source")
        report = b"exact verified report"

        def inspect_seed(argv, **kwargs):
            directory = Path(argv[-1])
            self.assertEqual((directory / "fault-report.json").read_bytes(), report)
            self.assertEqual({file.name for file in directory.iterdir()},
                             {"meta-data", "user-data", "binding.json", "source.tar", "fault-report.json"})

        with patch.object(backend, "run", side_effect=inspect_seed), patch.object(backend, "share"):
            backend.seed(self.work, self.binding, archive, fault_report=report)

    def test_fault_collector_requires_clean_exit_and_exact_child_marker(self):
        self.work.mkdir(mode=0o750)
        marker = self.work / "attempt.json"
        marker.write_bytes(encode(self.binding))
        marker.chmod(0o600)
        deadline = self.binding["issued"] + backend.ATTEMPT_SECONDS
        real_stat = os.stat

        def root_lstat(path):
            values = list(real_stat(path, follow_symlinks=False))
            values[4] = 0
            return os.stat_result(values)

        status = {"ActiveState": "active", "SubState": "exited", "Result": "success", "ExecMainStatus": "0"}
        with (patch.object(Path, "lstat", autospec=True, side_effect=root_lstat),
              patch.object(backend, "properties", return_value=status),
              patch.object(backend, "collect", return_value=b"fault report") as collect):
            with self.assertRaisesRegex(ValueError, "differs from its admission"):
                backend.collect_stopped_fault_report(self.binding, deadline + 1)
            status["ExecMainStatus"] = "1"
            with self.assertRaisesRegex(ValueError, "did not exit cleanly"):
                backend.collect_stopped_fault_report(self.binding, deadline)
            collect.assert_not_called()
            status["ExecMainStatus"] = "0"
            self.assertEqual(backend.collect_stopped_fault_report(self.binding, deadline), b"fault report")
            collect.assert_called_once_with(self.work, self.run_id, deadline, artifact=backend.FAULT_RESULT)
            marker.write_bytes(encode(self.binding | {"image_sha256": "f" * 64}))
            with self.assertRaisesRegex(ValueError, "marker differs"):
                backend.collect_stopped_fault_report(self.binding, deadline)

    def test_stopped_disk_uses_byte_preserving_download(self):
        payload = encode({"binding": self.binding, "results": {}})
        popen = subprocess.Popen

        def download(argv, **kwargs):
            self.assertEqual(argv[-3:], ["download", backend.RESULT, "-"])
            return popen([sys.executable, "-IB", "-c", f"import os; os.write(1, {payload!r})"], **kwargs)

        with patch.object(backend.subprocess, "Popen", side_effect=download):
            self.assertEqual(backend.collect(self.work, self.run_id, time.time() + 10), payload)

    def test_incomplete_stopped_disk_result_is_retained_without_signature(self):
        evidence = self.root / "evidence" / self.run_id
        evidence.parent.mkdir()
        payload = encode({"binding": self.binding, "results": {}})
        with patch.object(backend, "signed_output") as signer:
            with self.assertRaisesRegex(ValueError, "incomplete or unsuccessful matrix"):
                backend.record_result(self.run_id, payload, self.binding, broker_detail=assert_no_detail,
                                      observations=self.measurements)
        signer.assert_not_called()
        diagnostic = evidence / "stopped-disk-result.json"
        self.assertEqual(diagnostic.read_bytes(), payload)
        self.assertEqual(diagnostic.stat().st_mode & 0o777, 0o600)
        self.assertFalse((evidence / "result.json").exists())

    def test_unseeded_fault_claim_is_preserved_for_audit_but_never_signed(self):
        evidence = self.root / "evidence" / self.run_id
        evidence.parent.mkdir()
        raw = encode({"binding": self.binding, "results": {
            "P-NET-CONTROL": {"outcome": "pass", "exit_code": 0},
        }})
        with patch.object(backend, "signed_output") as signer:
            with self.assertRaisesRegex(ValueError, "independently verified fault evidence"):
                backend.record_result(self.run_id, raw, self.binding, broker_detail=assert_no_detail,
                                      observations=self.measurements)
        signer.assert_not_called()
        self.assertEqual((evidence / "stopped-disk-result.json").read_bytes(), raw)

    def measurements(self):
        return encode({"binding": self.binding, "reference": {}, "desktop": {}, "deployment": {}})

    def cutover_measurements(self, fault_rows, *, deployment_proof=True):
        deployment = {
            "contract": "writ-readiness/1", "governed_ready": True, "blocking": [],
            "probes": readiness_probes(), "qualification_binding": self.binding,
            "static_facts": {"contract": "writ-static-facts/1", "facts": {"process": "uid=100"}},
            "protected_input_sha256": dict.fromkeys(DEPLOYMENT_INPUT_PATHS, "b" * 64),
        }
        _, report, reference, parent_view, child_view = paired_records(self.binding, fault_rows)
        self.enterContext(patch("fault_observations.validate_job_denial_pair",
                                partial(validate_job_denial_pair, trusted_parent_observations=parent_view,
                                        trusted_child_observations=child_view)))
        reference["fault_guest"] = {"report_sha256": hashlib.sha256(report).hexdigest(), "cases": sorted(fault_rows)}
        return report, encode({"binding": self.binding, "reference": reference, "desktop": {},
                               "deployment": deployment if deployment_proof else {}})

    def broker_detail(self):
        return {"binding": self.binding, "observation": {
            "run_id": self.run_id, "source_sha": self.binding["source_sha"],
            "original_broker_pid": 101, "restarted_broker_pid": 201,
            "workload_pids": [102, 103], "original_permit": "permit-1",
            "original_receipt": "sha256:" + "f" * 64,
            "original_outcome": "unknown_reconcile", "replay_refusal": "IDEMPOTENCY_CONFLICT",
            "launcher_unit": "writ-job-launcher@instance.service",
            "successor_permit": "permit-2", "successor_receipt": "sha256:" + "e" * 64,
            "successor_attestation": "att-permit-2",
        }}

    def test_broker_observation_rejects_incomplete_or_inconsistent_recovery(self):
        detail = self.broker_detail()
        verify = backend.validate_broker_observation
        verify(encode(detail), self.binding)
        observation = detail["observation"]
        for field, value in (
            ("source_sha", "f" * 40), ("workload_pids", [True, 103]),
            ("restarted_broker_pid", 101), ("workload_pids", [102, 102]),
            ("successor_permit", "permit-3"), ("successor_attestation", "att-permit-1"),
            ("successor_receipt", observation["original_receipt"]), ("original_outcome", "pass"),
            ("replay_refusal", "OK"),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    verify(encode(detail | {"observation": observation | {field: value}}), self.binding)
        for original in (2**63 - 2, 2**63 - 1):
            row = observation | {
                "original_permit": f"permit-{original}",
                "successor_permit": f"permit-{original + 1}",
                "successor_attestation": f"att-permit-{original + 1}",
            }
            if original == 2**63 - 2:
                verify(encode(detail | {"observation": row}), self.binding)
            else:
                with self.assertRaisesRegex(ValueError, "does not bind the successor"):
                    verify(encode(detail | {"observation": row}), self.binding)
        with self.assertRaises(ValueError):
            verify(encode(detail | {"observation": {"run_id": self.run_id}}), self.binding)

    def test_complete_matrix_without_cutover_proof_cannot_be_signed(self):
        (self.root / "evidence").mkdir()
        manifest = Path(__file__).with_name("required-results.json").read_bytes()
        results = {name: {"exit_code": 0, "outcome": "pass"} for name in json.loads(manifest)}
        payload = encode({"binding": self.binding, "results": results})
        fault_rows = {name: results[name] for name in FAULT_ONLY_CASES}
        report, observed = self.cutover_measurements(fault_rows, deployment_proof=False)
        with (
            patch.object(backend, "bounded", return_value=manifest),
            patch.object(backend, "signed_output") as signer,
        ):
            with self.assertRaisesRegex(ValueError, "invalid deployment proof"):
                backend.record_result(self.run_id, payload, self.binding,
                                      broker_detail=lambda: encode(self.broker_detail()),
                                      observations=lambda: observed, fault_report=report, fault_rows=fault_rows)
        signer.assert_not_called()

    def test_broker_detail_is_retained_for_its_exact_attempt(self):
        evidence = self.root / "evidence" / self.run_id
        evidence.parent.mkdir()
        results = dict.fromkeys(CASES | {"BROKER-CRASH"}, {"exit_code": 0, "outcome": "pass"})
        payload = encode({"binding": self.binding, "results": results})
        fault_rows = {name: results[name] for name in CASES & FAULT_ONLY_CASES}
        report, observed = self.cutover_measurements(fault_rows)
        detail = self.broker_detail()
        detail["observation"]["run_id"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "broker observation differs"):
            backend.record_result(self.run_id, payload, self.binding, broker_detail=lambda: encode(detail),
                                  observations=lambda: observed, fault_report=report, fault_rows=fault_rows)
        self.assertFalse((evidence / "broker-crash.json").exists())
        (evidence / "stopped-disk-result.json").unlink()
        (evidence / "observations.json").unlink()
        (evidence / "fault-report.json").unlink()
        evidence.rmdir()
        detail["observation"]["run_id"] = self.run_id
        with self.assertRaisesRegex(ValueError, "incomplete or unsuccessful matrix"):
            backend.record_result(self.run_id, payload, self.binding, broker_detail=lambda: encode(detail),
                                  observations=lambda: observed, fault_report=report, fault_rows=fault_rows)
        self.assertEqual((evidence / "broker-crash.json").read_bytes(), encode(detail))
        self.assertFalse((evidence / "result.sig").exists())

    def test_premature_cutover_keeps_unsigned_records_without_collecting_broker_detail(self):
        evidence = self.root / "evidence" / self.run_id
        evidence.parent.mkdir()
        results = dict.fromkeys(CASES | {"BROKER-CRASH"}, {"exit_code": 0, "outcome": "pass"})
        results["P-USERNS-POSITIVE"] = {"exit_code": False, "outcome": "pass"}
        payload = encode({"binding": self.binding, "results": results})
        fault_rows = {name: results[name] for name in CASES & FAULT_ONLY_CASES}
        report, observed = self.cutover_measurements(fault_rows)
        with self.assertRaisesRegex(ValueError, "precedes the complete readiness matrix"):
            backend.record_result(self.run_id, payload, self.binding, broker_detail=assert_no_detail,
                                  observations=lambda: observed, fault_report=report, fault_rows=fault_rows)
        self.assertEqual((evidence / "stopped-disk-result.json").read_bytes(), payload)
        self.assertEqual((evidence / "observations.json").read_bytes(), observed)
        self.assertFalse((evidence / "broker-crash.json").exists())
        self.assertFalse((evidence / "result.sig").exists())

    def test_unbound_result_is_preserved_without_collecting_observations(self):
        evidence = self.root / "evidence" / self.run_id
        evidence.parent.mkdir()
        raw = encode({"binding": self.binding | {"source_sha": "f" * 40}, "results": {}})
        with self.assertRaisesRegex(ValueError, "wrong evidence binding"):
            backend.record_result(self.run_id, raw, self.binding, broker_detail=assert_no_detail,
                                  observations=assert_no_detail)
        self.assertEqual((evidence / "stopped-disk-result.json").read_bytes(), raw)
        self.assertFalse((evidence / "observations.json").exists())

    def test_noninteger_broker_exit_does_not_trigger_detail_collection(self):
        evidence = self.root / "evidence" / self.run_id
        evidence.parent.mkdir()
        raw = encode({"binding": self.binding, "results": {
            "BROKER-CRASH": {"outcome": "pass", "exit_code": False},
        }})
        with self.assertRaisesRegex(ValueError, "incomplete or unsuccessful matrix"):
            backend.record_result(self.run_id, raw, self.binding, broker_detail=assert_no_detail,
                                  observations=self.measurements)
        self.assertFalse((evidence / "broker-crash.json").exists())

    def test_observations_must_bind_the_attempt(self):
        evidence = self.root / "evidence" / self.run_id
        evidence.parent.mkdir()
        payload = encode({"binding": self.binding, "results": {}})
        with self.assertRaisesRegex(ValueError, "observations differ"):
            backend.record_result(self.run_id, payload, self.binding, broker_detail=assert_no_detail,
                                  observations=lambda: b"{}\n")
        self.assertTrue((evidence / "stopped-disk-result.json").is_file())
        self.assertFalse((evidence / "observations.json").exists())

    def test_signed_receipt_flushes_published_directory(self):
        key = self.root / "observer"
        allowed = self.root / "observer.allowed"
        namespace = "writ-m5a12-absence-v1"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        allowed.write_text("observer " + key.with_suffix(".pub").read_text())
        self.work.mkdir()
        payload = encode({"binding": self.binding})
        with patch.object(backend, "fsync_directory", wraps=backend.fsync_directory) as flush:
            backend.signed_output(self.work, self.run_id, payload, key, namespace)
        flush.assert_called_once_with(self.work)
        receipt = self.work / (self.run_id + ".json")
        signature = receipt.with_suffix(".sig")
        self.assertEqual(receipt.read_bytes(), payload)
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o640)
        verify_signature(allowed, signature, payload, "observer", namespace)


def assert_no_detail():
    raise AssertionError("unexpected broker detail request")
