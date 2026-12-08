import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import authority as a
import controller
from controller import protected_facts
from publisher_identity import attest, PERMISSIONS, SLUG


class EvidenceRecordTest(unittest.TestCase):
    def test_record_enforces_owner_mode_size_and_stable_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record = root / "receipt"
            record.write_bytes(b"fixture")
            record.chmod(0o640)
            uid = os.getuid()
            self.assertEqual(a.read_evidence_record(record, uid), b"fixture")
            with self.assertRaisesRegex(ValueError, "unsafe metadata"):
                a.read_evidence_record(record, uid + 1)
            link = root / "other"
            link.symlink_to(record)
            with self.assertRaises(OSError):
                a.read_evidence_record(link, uid)
            info = record.stat()
            changed = SimpleNamespace(st_size=info.st_size, st_mtime_ns=info.st_mtime_ns,
                                      st_ctime_ns=info.st_ctime_ns + 1)
            with patch.object(a.os, "fstat", side_effect=[info, changed]):
                with self.assertRaisesRegex(ValueError, "changed during read"):
                    a.read_evidence_record(record, uid)
            record.write_bytes(b"x" * (a.RECORD_LIMIT + 1))
            with self.assertRaisesRegex(ValueError, "unsafe metadata"):
                a.read_evidence_record(record, uid)

    def test_owner_intake_reads_operator_owned_regular_records_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            approval = root / "approval"
            approval.write_bytes(b"approval fixture")
            approval.chmod(0o644)
            self.assertEqual(a.read_evidence_record(approval), b"approval fixture")
            pipe = root / "pipe"
            os.mkfifo(pipe)
            with self.assertRaisesRegex(ValueError, "unsafe metadata"):
                a.read_evidence_record(pipe)

    def test_observer_records_use_the_configured_observer_uid(self):
        directory = Path("/unused")
        run_id = "a" * 64
        with (patch("controller.pwd.getpwnam", return_value=SimpleNamespace(pw_uid=1234)) as account,
              patch.object(a, "read_evidence_record", side_effect=[b"receipt", b"signature"]) as read):
            self.assertEqual(controller.observer_receipt(directory, run_id), (b"receipt", b"signature"))
        account.assert_called_once_with("writ-ci-observer")
        self.assertEqual([call.args for call in read.call_args_list],
                         [(directory / (run_id + extension), 1234) for extension in (".json", ".sig")])


class AdmissionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch.object(controller, "CONTROLLER_UID", os.getuid()))
        self.enterContext(patch("controller.pwd.getpwnam", return_value=SimpleNamespace(pw_uid=os.getuid())))
        self.db = a.open_ledger(self.root/"state")
        self.addCleanup(self.db.close)
        for role in ("owner","observer","controller"):
            p=self.root/role
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",p],check=True)
            (self.root/(role+".allowed")).write_text(role+" "+p.with_suffix(".pub").read_text())
        self.facts = {key:"a"*length for key,length in a.DIGESTS.items()}
        self.facts.update(repo=a.REPO,ref=a.REF,pr=1,manifest_sha256=a.MANIFEST)
        self.raw = a.issue(self.db,self.facts,now=100)
        self.run_id = json.loads(self.raw)["run_id"]
        self.manifest = Path(__file__).with_name("required-results.json").read_bytes()

    def sign(self, data, role, purpose):
        output = subprocess.check_output(["ssh-keygen","-Y","sign","-f",self.root/role,
                                          "-n","writ-m5a12-"+purpose+"-v1"],input=data,stderr=subprocess.DEVNULL)
        sig = self.root/"sig"
        sig.write_bytes(output)
        return sig

    def consume(self, role="owner", start=True, **changes):
        sig = self.sign(self.raw,role,"approval")
        run_id=a.consume(self.db,self.raw,sig,self.root/"owner.allowed",dict(self.facts,**changes),now=101)
        if start:
            self.ack_pending()
            from guest_command import admitted_command
            admitted_command(self.db,run_id,101)
        return run_id

    def ack_pending(self):
        self.db.execute("INSERT INTO pending_status VALUES (?)", (self.run_id,))

    def result(self):
        return {"binding":json.loads(self.raw),"results":{k:{"outcome":"pass","exit_code":0}
                for k in json.loads(self.manifest)}}

    def submit(self, raw, role="controller", now=102):
        signature = self.sign(raw, role, "results")
        a.evidence(self.db, self.run_id, raw, self.manifest, signature,
                   self.root/"controller.allowed", now=now)

    def test_fabricated_complete_matrix(self):
        self.consume()
        raw = a.encode(self.result())
        with self.assertRaises(subprocess.CalledProcessError):
            self.submit(raw, role="owner")
        self.assertEqual(self.absence(None), "failed")

    def test_launch_requires_owner_record_and_is_consumed_outside_sqlite(self):
        binding = json.loads(self.raw)
        approvals = self.root / "owner-approvals"
        approvals.mkdir(mode=0o700)
        with patch.object(controller, "owner_record_path",
                          side_effect=lambda run_id, suffix: approvals / (run_id + suffix)), \
                patch.object(controller, "protected_facts", side_effect=lambda path: json.loads(path.read_bytes())), \
                patch.object(controller, "CONFIG", self.root):
            self.db.execute("UPDATE attempts SET state='admitted'")
            with self.assertRaises(FileNotFoundError):
                controller.claim_owner_launch(binding, 3100)
            self.db.execute("UPDATE attempts SET state='issued'")
            signature = self.sign(self.raw, "owner", "approval")
            with patch.object(a.time, "time", return_value=101):
                controller.consume_owner_approval(self.db, self.raw, signature, self.facts)
            with self.assertRaisesRegex(ValueError, "differs"):
                controller.claim_owner_launch(dict(binding, image_sha256="f" * 64), 3100)
            with self.assertRaisesRegex(ValueError, "differs"):
                controller.claim_owner_launch(binding, 3101)
            controller.claim_owner_launch(binding, 3100)
            with self.assertRaises(FileExistsError):
                controller.claim_owner_launch(binding, 3100)

    def test_facts_reader_refuses_untrusted_metadata(self):
        path = self.root / "current-facts.json"
        path.write_bytes(a.encode(self.facts))
        link = self.root / "link"
        link.symlink_to(path)
        with self.assertRaises(OSError):
            protected_facts(link)
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, "untrusted owner facts"):
            protected_facts(fifo)
        if os.geteuid() != 0:
            with self.assertRaisesRegex(ValueError, "untrusted owner facts"):
                protected_facts(path)
        else:
            self.assertEqual(protected_facts(path), self.facts)
        path.chmod(0o666)
        with self.assertRaisesRegex(ValueError, "untrusted owner facts"):
            protected_facts(path)

    def test_claim_race_has_one_winner_and_restart_does_not_reopen_claim(self):
        binding = json.loads(self.raw)
        barrier = Barrier(4, timeout=5)

        def claim():
            barrier.wait()
            try:
                controller.claim_owner_launch(binding, 3100)
                return True
            except FileExistsError:
                return False

        with patch.object(controller, "owner_record_path",
                          side_effect=lambda run_id, suffix: self.root / (run_id + suffix)), \
                patch.object(controller, "CONFIG", self.root), \
                patch.object(controller, "protected_facts", side_effect=lambda p: json.loads(p.read_bytes())):
            signature = self.sign(self.raw, "owner", "approval")
            with patch.object(a.time, "time", return_value=101):
                controller.consume_owner_approval(self.db, self.raw, signature, self.facts)
            with ThreadPoolExecutor(max_workers=4) as workers:
                self.assertEqual(sum(workers.map(lambda _: claim(), range(4))), 1)
            restart = a.open_ledger(self.root / "state")
            try:
                a.reconcile_after_restart(restart)
                self.assertEqual(restart.execute("SELECT state FROM attempts").fetchone(), ("recovering",))
                with self.assertRaises(FileExistsError):
                    controller.claim_owner_launch(binding, 3100)
            finally:
                restart.close()

    def test_failed_approval_record_write_enters_recovery(self):
        signature = self.sign(self.raw, "owner", "approval")
        with patch.object(controller, "owner_record_path", return_value=self.root / "unwritten"), \
                patch.object(controller, "CONFIG", self.root), \
                patch.object(a.time, "time", return_value=101), \
                patch.object(controller, "write_owner_record", side_effect=OSError("disk unavailable")):
            with self.assertRaisesRegex(OSError, "disk unavailable"):
                controller.consume_owner_approval(self.db, self.raw, signature, self.facts)
        self.assertEqual(self.db.execute("SELECT state, reason FROM attempts").fetchone(),
                         ("recovering", "owner-approval-record-unavailable"))
        self.assertFalse((self.root / "unwritten").exists())

    def test_failed_claim_sync_cannot_be_retried_while_claim_is_visible(self):
        binding = json.loads(self.raw)
        with patch.object(controller, "owner_record_path",
                          side_effect=lambda run_id, suffix: self.root / (run_id + suffix)), \
                patch.object(controller, "CONFIG", self.root), \
                patch.object(controller, "protected_facts", side_effect=lambda p: json.loads(p.read_bytes())):
            signature = self.sign(self.raw, "owner", "approval")
            with patch.object(a.time, "time", return_value=101):
                controller.consume_owner_approval(self.db, self.raw, signature, self.facts)
            with patch.object(controller.os, "fsync", side_effect=OSError("claim sync failed")):
                with self.assertRaisesRegex(OSError, "claim sync failed"):
                    controller.claim_owner_launch(binding, 3100)
            with self.assertRaises(FileExistsError):
                controller.claim_owner_launch(binding, 3100)

    def test_signed_results_cannot_be_replayed(self):
        self.consume()
        raw = a.encode(self.result())
        self.submit(raw)
        with self.assertRaises(ValueError):
            self.submit(raw)
        self.assertEqual(self.absence(hashlib.sha256(raw).hexdigest()), "eligible")
        with self.assertRaises(ValueError):
            self.absence(hashlib.sha256(raw).hexdigest())

    def test_expired_signed_results(self):
        self.consume()
        with self.assertRaises(ValueError):
            self.submit(a.encode(self.result()), now=3100)

    def test_signed_noncanonical_results_cannot_qualify(self):
        self.consume()
        raw = json.dumps(self.result(), indent=2).encode("ascii")
        with self.assertRaisesRegex(ValueError, "noncanonical evidence"):
            self.submit(raw)
        self.assertEqual(self.absence(None), "failed")

    def absence(self, digest, role="observer", now=102):
        raw=a.encode({"binding":json.loads(self.raw),
                      "evidence_sha256":digest,"absent":["guest","overlay","seed","ephemeral_credentials"]})
        sig=self.sign(raw,role,"absence")
        return a.confirm_absence(self.db,self.run_id,raw,sig,self.root/"observer.allowed",now=now)

    def test_wrong_signer_substitution_replay(self):
        with self.assertRaises(subprocess.CalledProcessError):self.consume("observer")
        with self.assertRaises(ValueError):self.consume(head_sha="b"*40)
        self.consume()
        with self.assertRaises(ValueError):self.consume()

    def test_partial_and_cancelled_remain_failed(self):
        self.consume()
        result=self.result()
        result["results"].popitem()
        with self.assertRaises(ValueError):self.submit(a.encode(result))
        self.assertEqual(self.absence(None),"failed")

    def test_only_complete_matrix_and_observer_can_qualify(self):
        self.consume()
        raw=a.encode(self.result())
        self.submit(raw)
        digest=hashlib.sha256(raw).hexdigest()
        with self.assertRaises(subprocess.CalledProcessError):self.absence(digest,"owner")
        self.assertEqual(self.absence(digest),"eligible")

    def test_restart_and_expiry(self):
        self.consume()
        a.reconcile_after_restart(self.db)
        self.assertEqual(self.absence(None),"failed")
        with self.assertRaises(ValueError):self.consume()

    def test_expired_unconsumed_approval(self):
        sig=self.sign(self.raw,"owner","approval")
        with self.assertRaises(ValueError):
            a.consume(self.db,self.raw,sig,self.root/"owner.allowed",self.facts,now=400)

    def test_cancel_after_evidence(self):
        self.consume()
        raw=a.encode(self.result())
        self.submit(raw)
        a.fail(self.db,self.run_id,"cancelled")
        self.assertEqual(self.absence(hashlib.sha256(raw).hexdigest()),"failed")

    def test_late_cleanup(self):
        self.consume()
        raw=a.encode(self.result())
        self.submit(raw)
        self.assertEqual(self.absence(hashlib.sha256(raw).hexdigest(),now=3100),"failed")

    def test_control_revision_substitution(self):
        self.consume()
        result=self.result()
        result["binding"]["control_sha"]="b"*40
        with self.assertRaises(ValueError):
            self.submit(a.encode(result))

    def test_results_from_different_attempt(self):
        self.consume()
        result = self.result()
        result["binding"] = json.loads(a.issue(self.db, self.facts, now=101))
        with self.assertRaisesRegex(ValueError, "wrong evidence binding"):
            self.submit(a.encode(result))
        self.assertEqual(self.absence(None), "failed")

    def test_watchdog_retries_and_verifies_signed_absence(self):
        from watchdog import reconcile

        self.consume()
        adapters = self.root / "bin"
        receipts = self.root / "receipts"
        adapters.mkdir()
        receipts.mkdir()
        canaries = [self.root / name for name in
                    ("guest", "overlay", "seed", "ephemeral_credentials")]
        for canary in canaries:
            canary.touch()

        with self.assertRaisesRegex(ValueError, "incomplete or unsuccessful matrix"):
            self.submit(a.encode(dict(self.result(), results={})))
        # Both the outer controller failure handler and watchdog retry may run.
        a.fail(self.db, self.run_id, "execution-or-cleanup-failed")
        with self.assertRaises(FileNotFoundError):
            reconcile(self.db, adapters, self.root / "observer.allowed", receipts, now=3100)
        self.assertTrue(all(canary.exists() for canary in canaries))

        receipt = a.encode({
            "binding": json.loads(self.raw),
            "evidence_sha256": None, "absent": [path.name for path in canaries],
        })
        signature = self.sign(receipt, "observer", "absence").read_bytes()
        run = subprocess.run

        def run_adapter(argv, **kwargs):
            if argv[0] == adapters / "destroy-attempt":
                self.assertEqual(argv[1], self.run_id)
                for canary in canaries:
                    canary.unlink()
            elif argv[0] == adapters / "request-absence-observation":
                self.assertEqual(argv[1], self.run_id)
                self.assertTrue(all(not canary.exists() for canary in canaries))
                for extension, contents in ((".json", receipt), (".sig", signature)):
                    record = receipts / (self.run_id + extension)
                    record.write_bytes(contents)
                    record.chmod(0o640)
            else:
                return run(argv, **kwargs)

        with patch("watchdog.subprocess.run", side_effect=run_adapter):
            reconcile(self.db, adapters, self.root / "observer.allowed", receipts, now=3101)
        self.assertEqual(self.db.execute("SELECT state, reason FROM attempts WHERE id=?",
                                         (self.run_id,)).fetchone(),
                         ("failed", "invalid-evidence"))

    def test_watchdog_retries_unconfirmed_destruction(self):
        from watchdog import reconcile
        self.consume()
        with self.assertRaises(FileNotFoundError):
            reconcile(self.db,self.root,self.root/"observer.allowed",self.root,now=3100)
        (state,)=self.db.execute("SELECT state FROM attempts WHERE id=?",(self.run_id,)).fetchone()
        self.assertEqual(state,"recovering")
        self.assertEqual(self.absence(None),"failed")

    def test_controller_runs_and_cleans_up_through_fixed_operations(self):
        import controller

        self.consume(start=False)
        evidence_dir = self.root / "evidence" / self.run_id
        evidence_dir.mkdir(parents=True)
        receipts = self.root / "receipts"
        receipts.mkdir()
        canary = self.root / "dummy-guest"
        calls = []

        def invoke(operation, run_id, *, timeout=None):
            self.assertEqual(run_id, self.run_id)
            calls.append(operation)
            if operation == "execute-attempt":
                self.assertEqual(timeout, 2998)
                canary.touch()
                raw = a.encode(self.result())
                (evidence_dir / "result.json").write_bytes(raw)
                self.sign(raw, "controller", "results").replace(evidence_dir / "result.sig")
                for name in ("result.json", "result.sig"):
                    (evidence_dir / name).chmod(0o640)
            elif operation == "destroy-attempt":
                canary.unlink()
            elif operation == "request-absence-observation":
                self.assertFalse(canary.exists())
                raw = a.encode({
                    "binding": json.loads(self.raw),
                    "evidence_sha256": hashlib.sha256((evidence_dir / "result.json").read_bytes()).hexdigest(),
                    "absent": ["guest", "overlay", "seed", "ephemeral_credentials"],
                })
                (receipts / (run_id + ".json")).write_bytes(raw)
                self.sign(raw, "observer", "absence").replace(receipts / (run_id + ".sig"))
                for extension in (".json", ".sig"):
                    (receipts / (run_id + extension)).chmod(0o640)

        self.ack_pending()
        with patch.multiple(controller, STATE=self.root, CONFIG=self.root, RECEIPTS=receipts,
                            invoke=invoke), patch("controller.check_backend"), \
                patch("controller.time.time", return_value=102):
            self.assertEqual(controller.execute(self.db, self.run_id), "eligible")
        self.assertEqual(calls, ["execute-attempt", "destroy-attempt", "request-absence-observation"])

    def test_controller_requires_cleanup_backend_before_starting(self):
        import controller
        import host_adapter

        self.consume(start=False)
        for operation in ("execute-attempt", "request-absence-observation"):
            path = self.root / operation
            path.touch(mode=0o700)
        with patch.object(host_adapter, "BACKEND", self.root):
            with self.assertRaisesRegex(FileNotFoundError, "destroy-attempt"):
                controller.execute(self.db, self.run_id)
        state, = self.db.execute("SELECT state FROM attempts WHERE id=?", (self.run_id,)).fetchone()
        self.assertEqual(state, "admitted")

    def test_unresolved_publication_fences_admission_and_execution(self):
        from guest_command import admitted_command

        self.db.execute("INSERT INTO publication_intent VALUES (1, ?, 'success')", ("f" * 64,))
        with self.assertRaisesRegex(ValueError, "unresolved status write"):
            self.consume(start=False)
        self.db.execute("DELETE FROM publication_intent")
        self.consume(start=False)
        self.ack_pending()
        self.db.execute("INSERT INTO publication_intent VALUES (1, ?, 'pending')", (self.run_id,))
        with self.assertRaises(ValueError):
            admitted_command(self.db, self.run_id, 101)

    def test_vm_command_requires_live_admission(self):
        from guest_command import admitted_command
        with self.assertRaises(ValueError):
            admitted_command(self.db,self.run_id,100)
        self.consume(start=False)
        with self.assertRaisesRegex(ValueError, "pending status"):
            admitted_command(self.db,self.run_id,101)
        self.ack_pending()
        argv,remaining=admitted_command(self.db,self.run_id,200)
        with self.assertRaises(ValueError):
            admitted_command(self.db,self.run_id,201)
        self.assertEqual(remaining,2900)
        self.assertEqual(argv[argv.index("-nic")+1],"none")
        self.assertNotIn("-virtfs",argv)
        with self.assertRaises(ValueError):
            admitted_command(self.db,self.run_id,3100)


class PublisherTest(unittest.TestCase):
    def test_scope(self):
        app={"slug":SLUG,"owner":{"login":"infinri"},"html_url":"https://github.com/apps/"+SLUG,
             "id":88,"permissions":PERMISSIONS,"events":[]}
        install={"app_id":88,"id":9,"account":{"login":"infinri"},"repository_selection":"selected",
                 "permissions":PERMISSIONS,"suspended_at":None}
        repos={"total_count":1,"repositories":[{"full_name":"infinri/Writ"}]}
        self.assertEqual(attest(app,install,repos)["installation_id"],9)
        with self.assertRaises(ValueError):attest(app,install,dict(repos,total_count=2))
        with self.assertRaises(ValueError):attest(app,dict(install,permissions=dict(PERMISSIONS,contents="write")),repos)
