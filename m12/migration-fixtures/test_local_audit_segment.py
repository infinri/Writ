"""Exercise bounded stopped-ledger closure, replay, scope and chain verification."""

from contextlib import closing
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from local_audit_segment import archive_path, project_workflow, run, ZERO
from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES


class LocalAuditSegmentTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / "approval #1.sqlite"
        self.lock = Path(str(self.source) + ".owner")
        self.lock.touch(mode=0o600)
        self.scope = ("e" * 32, "tenant", "project")
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            for path in SCHEMA_FILES:
                db.executescript((SCHEMA_DIR / path).read_text())
            db.execute("INSERT INTO meta VALUES ('ledger_id',?)", self.scope[:1])
            db.execute("INSERT INTO ledger_sequence(kind,reference) VALUES ('decision','order-canary')")
            for seq, tenant, project, target in [(1, "tenant", "project", "one"), (2, "tenant", "other", "private"),
                                                  (3, "tenant", "project", "three"), (4, "foreign", "project", "foreign")]:
                db.execute("""INSERT INTO approval_events(seq,kind,target_id,tenant_id,project_id,at,
                    provenance_version,ledger_seq) VALUES (?,'approved',?,?,?,?, 'writ-provenance-2',1)""",
                    (seq, target, tenant, project, f"2026-12-08T00:00:00.{seq}Z"))
            db.commit()

    def call(self, **changes):
        ledger_id, tenant, project = self.scope
        fields = dict(mode="close", source=self.source, archive_dir=self.root, ledger_id=ledger_id,
                      tenant=tenant, project=project, after=0, through=2, scope_event=1,
                      previous_after=None, previous_sha256=ZERO)
        return run(SimpleNamespace(**(fields | changes)))

    def test_private_chained_closure_and_exact_retry_survive_upgrade(self):
        original = self.source.read_bytes()
        first = self.call()
        self.assertEqual(first, self.call())
        self.assertEqual(self.source.read_bytes(), original)
        self.assertFalse(Path(str(self.source) + "-wal").exists())
        self.assertFalse(Path(str(self.source) + "-shm").exists())
        path = archive_path(self.root, *self.scope, 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), first["sha256"])
        self.assertNotIn(b"private", raw)
        self.assertNotIn(b"order-canary", raw)
        self.assertEqual([e["target_id"] for e in json.loads(raw)["events"]], ["one"])
        self.assertEqual(json.loads(raw)["latest_event_at"], "2026-12-08T00:00:00.1Z")
        chain = dict(after=2, through=4, previous_after=0, previous_sha256=first["sha256"])
        second = self.call(**chain)
        self.assertEqual(self.call(**chain, mode="verify", sha256=second["sha256"]), second)
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript((SCHEMA_DIR / "schema_delegation.sql").read_text())
            db.execute("UPDATE meta SET value='writ-ledger-7' WHERE key='schema_version'")
            db.commit()
        self.assertEqual(self.call(**chain), second)
        with self.assertRaises((ValueError, OSError)):
            self.call(**(chain | {"project": "other", "scope_event": 2}))

    def test_wrong_scope_range_owner_or_history_is_refused(self):
        first = self.call()
        for changes in [dict(project="other"), dict(ledger_id="b" * 32), dict(through=5),
                        dict(through=257), dict(through=1), dict(after=1, through=2), dict(tenant="*"),
                        dict(previous_sha256="a"*64), dict(mode="verify", sha256="b"*64)]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.call(**changes)
        with self.lock.open("rb") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.call()
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE ledger_sequence SET reference='replaced'")
            db.commit()
        with self.assertRaises(ValueError):
            self.call(mode="verify", sha256=first["sha256"])
        with self.assertRaises(ValueError):
            self.call(after=2, through=3, previous_after=0, previous_sha256=first["sha256"])
        self.assertFalse(archive_path(self.root, *self.scope, 2).exists())

    def test_installed_owner_command_closes_and_verifies(self):
        from assemble_distribution import assemble

        root = Path(__file__).resolve().parents[2]
        manifest = Path(__file__).with_name("legacy-approval-operator-files.json")
        package, installed = self.root / "operators.tar", self.root / "installed"
        assemble(root, manifest.read_bytes(), package)
        installed.mkdir()
        with tarfile.open(package, "r:") as archive:
            archive.extractall(installed, filter="data")
        program = [sys.executable, "-E", "-B", installed / "m12/migration-fixtures/local_audit_segment.py"]
        args = ["--source", self.source, "--archive-dir", self.root, "--ledger-id", self.scope[0],
                "--tenant", "tenant", "--project", "project", "--scope-event", "1", "--after", "0", "--through", "2"]
        first = json.loads(subprocess.check_output(program + ["close", *args], cwd=installed))
        self.assertEqual(json.loads(subprocess.check_output(
            program + ["verify", *args, "--sha256", first["sha256"]], cwd=installed)), first)
        refused = subprocess.run(program + ["verify", *args, "--sha256", ZERO], cwd=installed,
                                 capture_output=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, b"")
        self.assertEqual(refused.stderr.decode().strip(), "private approval segment unavailable")

    def test_committed_wal_and_changed_archive_are_detected(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("UPDATE approval_events SET target_id='committed-in-wal' WHERE seq=1")
            db.commit()
            first = self.call()
            path = archive_path(self.root, *self.scope, 0)
            self.assertIn(b"committed-in-wal", path.read_bytes())
        path.write_bytes(b"tampered\n")
        with self.assertRaises(ValueError):
            self.call(mode="verify", sha256=first["sha256"])
        with self.assertRaises(ValueError):
            self.call()

    def test_workflow_receipt_scope_consumption_and_stream_specific_chain(self):
        fp = "sha256:" + "c" * 64
        with closing(sqlite3.connect(self.source)) as db:
            db.executemany("INSERT INTO workflow_events VALUES (?,?,?,?,?,?,?,?,?,?)", [
                (1, "tenant", "project", "work", "create", None, "planning", 0, None, None),
                (2, "tenant", "other", "foreign", "create", None, "hidden", 0, None, None),
                (3, "tenant", "project", "work", "promote", "verifying", "accepted", 2, "promotion:work:2", "rec"),
            ])
            db.execute("INSERT INTO promotion_receipts VALUES ('tenant','key',?,'promotion:work:2','project','work',2)", (fp,))
            db.execute("INSERT INTO consumed_records VALUES ('rec','tenant','key')")
            db.commit()
        first = self.call(stream="workflow")
        self.assertNotEqual(first["sha256"], self.call()["sha256"])
        path = archive_path(self.root, *self.scope, 0, "workflow")
        head = json.loads(path.read_bytes())
        self.assertNotIn(b"hidden", path.read_bytes())
        self.assertIsNone(head["latest_event_at"])
        self.assertIsNone(head["events"][0]["at"])
        tail = dict(stream="workflow", after=2, through=3, previous_after=0, previous_sha256=first["sha256"])
        closed = self.call(**tail)
        self.assertEqual(self.call(mode="verify", sha256=closed["sha256"], **tail), closed)
        last = json.loads(archive_path(self.root, *self.scope, 2, "workflow").read_bytes())["events"][0]
        self.assertEqual(last["promotion_receipt"], {"idempotency_key":"key", "request_fingerprint":fp})
        self.assertEqual(last["consumed_record"], "rec")
        replica = self.root/"audit-replica"
        with closing(sqlite3.connect(replica)) as db, db:
            db.executescript((Path(__file__).resolve().parents[2]/"m6/management/src/audit_workflow.sql").read_text())
            db.execute("INSERT INTO audit_workflow_source VALUES(1,?)",self.scope[:1])
        intake = SimpleNamespace(archive_dir=self.root,replica=replica,ledger_id=self.scope[0],
                                 tenant="tenant",project="project",after=2,sha256=closed["sha256"])
        self.assertEqual(project_workflow(intake)["projected"],1)
        self.assertEqual(project_workflow(intake)["projected"],1)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("INSERT INTO consumed_attestations VALUES('runner-receipt','rec','tenant','key')")
            fields = ('signed','tenant','project','task','work','verifying','accepted','rec','review','snapshot',fp,
                      'policy','1',fp,1,'2026-12-08T00:00:00Z','2026-12-09T00:00:00Z','issuer','subject','private-credential',
                      'challenge','v2','[]')
            db.execute("INSERT INTO signoffs VALUES("+",".join("?"*len(fields))+")",fields)
            db.execute("INSERT INTO consumed_signoffs VALUES('signed','tenant','key')")
            criteria = [
                {"criterion":"execute","evaluation":"eval1","evaluator":"runner","trust":"M",
                 "reported_mandatory":True,"reported_result":"pass","attestation":"runner-receipt",
                 "signoff":None,"resolved_evidence":[fp]},
                {"criterion":"review","evaluation":"eval2","evaluator":"human","trust":"H",
                 "reported_mandatory":True,"reported_result":"pass","attestation":None,
                 "signoff":"signed","resolved_evidence":[]},
            ]
            authorization = {"criteria":criteria, "grant_sha256":fp, "authorization_policy":fp}
            db.execute("INSERT INTO meta VALUES('workflow-promotion-audit-v1/promotion:work:2',?)",
                       (json.dumps(dict(authorization,tenant="tenant",project="project",workflow="work",
                                        record="rec",fingerprint=fp)),))

        proof = self.call(stream="workflow-evidence",through=3)
        self.assertEqual(self.call(stream="workflow-evidence",through=3,mode="verify",sha256=proof["sha256"]),proof)
        # The independent proof extends the same scoped event without changing the historical archive.
        self.assertEqual(self.call(mode="verify", sha256=closed["sha256"], **tail),closed)
        enriched=SimpleNamespace(**(vars(intake)|{"stream":"workflow-evidence","after":0,"sha256":proof["sha256"]}))
        self.assertEqual(project_workflow(enriched)["projected"],2)
        with closing(sqlite3.connect(replica)) as db:
            attested,signed=db.execute("SELECT attestations,signoffs FROM audit_workflow_proofs WHERE sequence=3").fetchone()
            self.assertEqual(json.loads(attested),["runner-receipt"])
            raw = db.execute("SELECT authorization FROM audit_workflow_proofs WHERE sequence=3").fetchone()[0]
            self.assertEqual(json.loads(raw),authorization)

            self.assertEqual(json.loads(signed),[{"signoff":"signed","criterion":"review"}])
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE signoffs SET project_id='other'")
        with self.assertRaisesRegex(ValueError,"signoff differs"):
            self.call(stream="workflow-evidence",through=3,mode="verify",sha256=proof["sha256"])
        with closing(sqlite3.connect(replica)) as db, db:
            self.assertEqual(db.execute("SELECT workflow_id,revision,consumed_record,fingerprint FROM audit_workflow_events WHERE sequence=3").fetchall(),
                             [("work",2,"rec",fp)])
            db.execute("UPDATE audit_workflow_events SET revision=7")
        with self.assertRaisesRegex(ValueError,"conflicts"):
            project_workflow(intake)
        intake.sha256 = ZERO
        with self.assertRaisesRegex(ValueError,"commitment"):
            project_workflow(intake)
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE promotion_receipts SET project_id='other'")
            db.commit()
        with self.assertRaises(ValueError):
            self.call(mode="verify", sha256=closed["sha256"], **tail)
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE promotion_receipts SET project_id='project'")
            db.execute("UPDATE consumed_records SET idempotency_key='different'")
            db.commit()
        with self.assertRaises(ValueError):
            self.call(**tail)

    def test_attempt_archive_requires_original_scope_and_atomic_refusal_record(self):
        attempt = {"tenant_id":"tenant","project_id":"project","workflow_id":"work","revision":2,
                   "from_state":"verifying","to_state":"accepted","decision_status":"require_approval",
                   "decision_reason":"APPROVAL_REQUIRED","record_id":"record","grant_presented":False,
                   "outcome":"refused","request_fingerprint":"sha256:"+"7"*64,"request_id":"original"}
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executemany("INSERT INTO audit_refusals(seq,code) VALUES(?,?)",
                           [(1,"HISTORICAL"),(2,"APPROVAL_MISSING"),(3,"APPROVAL_MISSING"),(4,"PROGRESS_UNKNOWN")])
            for seq,row in [(2,attempt),(3,attempt|{"project_id":"other","request_id":"foreign-canary"}),
                            (4,attempt|{"outcome":"unknown","decision_status":None,"decision_reason":None,
                                        "record_id":None,"request_id":"untrusted label <test>"})]:
                db.execute("INSERT INTO meta VALUES(?,?)",("workflow-transition-refusal-v1/"+str(seq),json.dumps(row)))
        args=dict(stream="workflow-attempt",through=4,scope_event=2)
        archive=self.call(**args)
        self.assertEqual(self.call(**args,mode="verify",sha256=archive["sha256"]),archive)
        raw=archive_path(self.root,*self.scope,0,"workflow-attempt").read_bytes()
        self.assertNotIn(b"foreign-canary",raw)
        self.assertNotIn(b"HISTORICAL",raw)
        self.assertNotIn(b"untrusted label",raw)
        self.assertEqual([e["seq"] for e in json.loads(raw)["events"]],[2,4])
        replica=self.root/"audit-replica"
        with closing(sqlite3.connect(replica)) as db, db:
            db.executescript((Path(__file__).resolve().parents[2]/"m6/management/src/audit_workflow.sql").read_text())
            db.execute("INSERT INTO audit_workflow_source VALUES(1,?)",self.scope[:1])
        intake=SimpleNamespace(archive_dir=self.root,replica=replica,ledger_id=self.scope[0],tenant="tenant",
                               project="project",after=0,stream="workflow-attempt",sha256=archive["sha256"])
        self.assertEqual(project_workflow(intake)["projected"],2)
        self.assertEqual(project_workflow(intake)["projected"],2)
        with closing(sqlite3.connect(replica)) as db:
            recorded=[json.loads(facts) for (facts,) in db.execute("SELECT facts FROM audit_workflow_attempts ORDER BY sequence")]
        self.assertFalse(recorded[0]["grant_presented"])
        self.assertIsNone(recorded[1]["decision_reason"])
        self.assertEqual(recorded[1]["outcome"],"unknown")
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE audit_refusals SET code='CHANGED' WHERE seq=2")
        with self.assertRaisesRegex(ValueError,"differs from its source"):
            self.call(**args,mode="verify",sha256=archive["sha256"])
        with self.assertRaisesRegex(ValueError,"scope does not match"):
            self.call(**(args|{"scope_event":1}))

    def test_decision_owner_corroborates_scoped_challenge_and_grant(self):
        for seq, project, verdict, label in [(1, "project", "approved", "g"), (2, "foreign", "denied", None)]:
            r, c, at = f"request-{seq}", f"challenge-{seq}", "2026-12-08T00:00:00Z"
            with closing(sqlite3.connect(self.source)) as db:
                db.execute("INSERT INTO approval_requests VALUES (?,'tenant',?,'ctx','fp',?,?,?)",
                           (r, project, at, at, verdict))
                db.execute("""INSERT INTO challenges VALUES (?,?,x'12','issuer','subject','[]',?,?,
                        'tenant',?,?,'fp','policy',1,?,?,'key','rp','origin','consumed',NULL,NULL)""",
                        (c, c, "approve" if label else "deny", verdict, project, r, at, at))
                db.execute("INSERT INTO approval_decisions VALUES (?,?,?,'issuer','subject','credential','local',?,?,?,?)",
                           (seq, r, verdict, at, c, "writ-provenance-2", label))
                db.execute("INSERT INTO ledger_sequence(kind,reference) VALUES ('decision',?)", (c,))
                if label:
                    db.execute("INSERT INTO approval_grants VALUES (?,?,?)", (label, r, c))
                db.commit()
        first = self.call(stream="decision")
        self.assertEqual(self.call(stream="decision", mode="verify", sha256=first["sha256"]), first)
        raw = archive_path(self.root, *self.scope, 0, "decision").read_bytes()
        self.assertNotIn(b"request-2", raw)
        self.assertEqual(json.loads(raw)["events"][0]["grant_label"], "g")
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE approval_grants SET challenge_id='different'")
            db.commit()
        with self.assertRaises(ValueError):
            self.call(stream="decision")

    def test_admin_segments_preserve_scoped_provenance_and_only_explicit_ordering(self):
        dig = "sha256:" + "a" * 64
        target = f"evaluator-publication:tenant/project/check/1/{dig}~{dig}~4/{dig}/{dig}/{dig}"
        with closing(sqlite3.connect(self.source)) as db:
            for index, owner, ref in [(1,"project","wf"), (2,"other","foreign-operator"),
                                      (3,"project","wf"), (4,"project",target)]:
                db.execute("INSERT INTO admin_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (index, "register_evaluator" if index==4 else "update_artifact","tenant",owner,ref,
                            "operator","issuer","local","source-approval",f"2026-12-08T00:00:0{index}Z"))
            db.execute("INSERT INTO ledger_sequence(seq,kind,reference) VALUES(4,'administration',?)", (target,))
            db.commit()
        params=dict(stream="administration",through=4)
        closed=self.call(**params)
        self.assertEqual(self.call(mode="verify",sha256=closed["sha256"],**params),closed)
        path=archive_path(self.root,*self.scope,0,"administration")
        archive=json.loads(path.read_bytes())
        self.assertNotIn(b"foreign-operator",path.read_bytes())
        self.assertEqual(archive["latest_event_at"],"2026-12-08T00:00:04Z")
        self.assertEqual([event["ledger_seq"] for event in archive["events"]],[None,None,4])
        self.assertEqual(archive["events"][2]["evidence_ref"],"source-approval")
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE ledger_sequence SET reference='foreign' WHERE seq=4")
            db.commit()
        with self.assertRaises(ValueError):
            self.call(mode="verify",sha256=closed["sha256"],**params)

    def test_complete_bounded_range_excludes_foreign_events_and_supports_empty_window(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.executemany("""INSERT INTO approval_events(seq,kind,target_id,tenant_id,project_id,at,
                provenance_version) VALUES (?,'request_created','later','tenant','project',
                '2026-12-08T00:00:01Z','writ-provenance-2')""", [(i,) for i in range(5, 261)])
            db.commit()
        first = self.call(through=256)
        path = archive_path(self.root, *self.scope, 0)
        payload = json.loads(path.read_bytes())
        self.assertEqual(len(payload["events"]), 254)
        self.assertEqual(payload["latest_event_at"], "2026-12-08T00:00:01Z")
        self.assertEqual(self.call(mode="verify", through=256, sha256=first["sha256"]), first)
        self.call(tenant="foreign", scope_event=4, through=3)
        foreign = json.loads(archive_path(self.root, self.scope[0], "foreign", "project", 0).read_bytes())
        self.assertEqual(foreign["events"], [])
        self.assertIsNone(foreign["latest_event_at"])


if __name__ == "__main__":
    unittest.main()
