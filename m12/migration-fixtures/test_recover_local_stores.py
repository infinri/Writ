"""Exercise the installed stopped-owner encrypted capture and stage operator."""

from contextlib import closing
import hashlib
import fcntl
import json
import os
import shutil
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

from assemble_distribution import assemble
from recover_local_stores import canonical_digest
from stage_legacy_collision import stopped_writer
from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES


@unittest.skipUnless(sys.platform.startswith("linux"), "native Linux OpenSSL CMS operator")
class ControlledRecovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ledger_id = "a" * 32
        self.files = {}
        tenant, project = getattr(self, "test_scope", ("t", "p"))
        fp = "sha256:" + "a" * 64
        b = b"example"
        blob = "sha256:" + hashlib.sha256(b).hexdigest()
        manifest = canonical_digest({"contract":"writ-snapshot-manifest/1", "files":[{"digest": blob, "path":"a"}]})
        snap = "snap-" + canonical_digest({"contract":"writ-snapshot-id/1", "manifest_digest":manifest,
                                           "project_id":project,"tenant_id":tenant})[7:]
        for name, schemas in (("ledger", SCHEMA_FILES), ("effects", ["effects.sql"]),
                              ("snapshots", ["snapshots.sql"])):
            path = self.root / (name + ".db")
            self.files[name] = path
            Path(str(path) + ".owner").touch(mode=0o600)
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                for schema in schemas:
                    db.executescript((SCHEMA_DIR / schema).read_text())
                db.execute("INSERT INTO meta VALUES ('ledger_id',?)", (self.ledger_id,))
                if name == "ledger":
                    db.execute("INSERT INTO receipts VALUES (?,'req',?,NULL,'observed_success')", (tenant,fp))
                    db.execute("INSERT INTO receipt_permits VALUES (?,'req',1)", (tenant,))
                    db.execute("INSERT INTO workflows VALUES(?,?,'w','t','planning',1,?,?,NULL,NULL,NULL,NULL,NULL,NULL)", (tenant,project,snap, manifest))
                if name == "effects":
                    db.execute("INSERT INTO consumed_permits VALUES ('permit-1',?,'req',?,'applied')", (tenant,fp))
                    db.execute("INSERT INTO effects VALUES (1,'permit-1',?,'req',?)", (tenant,fp))
                if name == "snapshots":
                    db.execute("INSERT INTO snapshots VALUES (?,?,?,?,1,?)", (tenant,project,snap, manifest, len(b)))
                    db.execute("INSERT INTO blobs VALUES(?,?,?)", (blob, len(b), b))
                    db.execute("INSERT INTO snapshot_files VALUES (?,?,?,'a',?,?)", (tenant,project,snap, blob, len(b)))
                db.commit()
        if delivery := os.environ.get("WRIT_TEST_NATIVE_DELIVERY"):
            installed = Path(delivery).resolve(strict=True)
        else:
            root = Path(__file__).resolve().parents[2]
            bundle = self.root / "operators.tar"
            assemble(root, Path(__file__).with_name("legacy-approval-operator-files.json").read_bytes(), bundle)
            installed = self.root / "installed"
            installed.mkdir()
            with tarfile.open(bundle) as tar:
                tar.extractall(installed, filter="data")
        self.program = installed / "m12/migration-fixtures/recover_local_stores.py"

    def profile(self, generation):
        cert = self.root / f"recipient-{generation}.pem"
        key = self.root / f"key-{generation}"
        subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:3072", "-noenc", "-days", "1",
                        "-subj", "/CN=disposable-recovery", "-keyout", key, "-out", cert],
                       capture_output=True, check=True)
        profile = self.root / f"profile-{generation}"
        profile.write_text(json.dumps({"contract": "writ-controlled-local-recovery/1",
                                      "ledger_id": self.ledger_id, "generation": generation,
                                      "max_bytes": 4*1024*1024,
                                      "recipient_sha256": hashlib.sha256(cert.read_bytes()).hexdigest()}))
        profile.chmod(0o600)
        return key, ["--profile", profile, "--profile-sha256", hashlib.sha256(profile.read_bytes()).hexdigest(),
                     "--scratch", self.root, "--recipient", cert]

    def command(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-E", "-B", self.program, *args], capture_output=True)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(result.stdout)

    def test_pinned_encryption_rotation_replay_and_inconsistent_cut(self):
        key1, profile1 = self.profile(1)
        key2, profile2 = self.profile(2)
        stores = [item for name, path in self.files.items() for item in ("--"+name, path)]
        archive = self.root/"gen1.cms"
        capture = ["capture", *stores, "--destination", archive]
        with stopped_writer(self.files["effects"]):
            self.command(*capture, *profile1, ok=False)
        first = self.command(*capture, *profile1)
        self.assertNotIn(b"SQLite format 3", archive.read_bytes())
        second_archive = self.root/"gen2.cms"
        second = self.command("capture", *stores, "--destination", second_archive, *profile2)
        self.assertNotEqual(first["archive_sha256"], second["archive_sha256"])
        stage = self.root/"stage"
        restore = ["restore", "--archive", archive, "--archive-sha256", first["archive_sha256"],
                   "--destination", stage]
        self.command(*restore, *profile2, "--key", key2, ok=False)
        self.command(*restore, *profile1, "--key", key2, ok=False)
        self.assertFalse(stage.exists())
        restored = self.command(*restore, *profile1, "--key", key1)
        self.assertEqual(self.command(*restore, *profile1, "--key", key1), restored)
        self.assertEqual(sorted(x.name for x in stage.iterdir()), ["effects","ledger","snapshots"])
        with closing(sqlite3.connect(stage/"effects")) as db:
            self.assertEqual(db.execute("SELECT result FROM consumed_permits").fetchone(), ("applied",))
        (stage/"effects").write_bytes(b"changed")
        self.command(*restore, *profile1, "--key", key1, ok=False)
        self.assertEqual((stage/"effects").read_bytes(), b"changed")
        archive.write_bytes(archive.read_bytes()[:-1])
        self.command(*restore, *profile1, "--key", key1, ok=False)
        with closing(sqlite3.connect(self.files["effects"])) as db:
            db.execute("DELETE FROM effects")
            db.execute("DELETE FROM consumed_permits")
            db.commit()
        divergent = self.root/"missing-effect.cms"
        self.command("capture", *stores, "--destination", divergent, *profile1, ok=False)
        self.assertFalse(divergent.exists())

    def test_scheduled_capture_overlap_missed_period_and_recovery(self):
        from scheduled_backup import capture, load
        key, flags = self.profile(1)
        directory = self.root/"archives"
        directory.mkdir(mode=0o700)
        config = self.root/'daily $job%.json'
        profile = {"contract":"writ-local-backup-schedule/1","period":"daily",
                   "profile":str(flags[1]),"profile_sha256":flags[3],"directory":str(directory),
                   "scratch":str(self.root),"recipient":str(flags[-1]),
                   **{k:str(v) for k,v in self.files.items()}}
        config.write_text(json.dumps(profile))
        config.chmod(0o600)
        command = self.program.with_name("scheduled_backup.py")
        launch = [sys.executable, "-E", "-s", "-S", "-B", command]
        service = subprocess.check_output([*launch,"service",config]).decode()
        self.assertIn('daily $$job%%.json"',service)
        self.assertIn('--period daily',service)
        timer = subprocess.check_output([*launch,"timer",config]).decode()
        self.assertIn("OnCalendar=*-*-* 00:00:00 UTC",timer)
        self.assertIn("Persistent=true",timer)
        if analyzer := shutil.which("systemd-analyze"):
            service_path = self.root/"writ-backup.service"
            service_path.write_text(service)
            timer_path = self.root/"writ-backup.timer"
            timer_path.write_text(timer)
            subprocess.run([analyzer, "verify", service_path, timer_path], check=True)
        mutable = self.root/"mutable"
        mutable.mkdir()
        mutable.chmod(0o777)
        inner = mutable/"private"
        inner.mkdir(mode=0o700)
        for field in ("directory", "scratch"):
            config.write_text(json.dumps(profile | {field:str(inner)}))
            self.assertNotEqual(subprocess.run([*launch,"capture",config],capture_output=True).returncode,0)
        config.write_text(json.dumps(profile))
        run = [*launch,"capture",config,"--period","daily"]
        with stopped_writer(self.files["ledger"]):
            self.assertNotEqual(subprocess.run(run,capture_output=True).returncode,0)
        self.assertEqual(list(directory.iterdir()),[])
        fd = os.open(directory,os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertNotEqual(subprocess.run(run,capture_output=True).returncode,0)
        finally:
            os.close(fd)
        first = json.loads(subprocess.check_output(run))
        self.assertEqual(json.loads(subprocess.check_output(run)),first)
        initial = first["period_start"]
        slot = directory/str(initial)
        self.command("restore","--archive",slot/"archive.cms","--archive-sha256",first["archive_sha256"],
                     "--destination",self.root/"readback","--key",key,*flags)
        period,pin,output,args = load(config)
        later = capture(args,output,pin,period,initial+2*86400+180)
        self.assertEqual(later["period_start"],initial+2*86400)
        self.assertFalse((directory/str(initial+86400)).exists())
        self.assertEqual(json.loads((slot/"receipt.json").read_bytes()),first)
        with (slot/"archive.cms").open("ab") as stream:
            stream.write(b"altered")
        self.assertNotEqual(subprocess.run(run,capture_output=True).returncode,0)

    def test_capture_and_stage_the_pinned_recall_state_and_mutation_journal(self):
        # The four-owner profile uses the full native installation, including the
        # same Recall authority modules shipped for inspection and reconciliation.
        delivery = os.environ.get("WRIT_TEST_NATIVE_DELIVERY")
        root = Path(delivery).resolve(strict=True) if delivery else Path(__file__).resolve().parents[2]
        self.program = root / "m12/migration-fixtures/recover_local_stores.py"
        sys.path.insert(0, str(root / "m8"))
        from durable_recall import SQLiteRecall
        from recall_fixture import Consent, Memory, Provenance, Scope

        scope = Scope("t", "p")
        path = self.root / "recall.sqlite"
        owner = SQLiteRecall.create(path, scope, "generation-1")
        body = "consented recovery example"
        memory = Memory(Consent(scope, "consent", "person", "entry", 1,
                                Provenance("catalog", "sha256:" + "a" * 64, 1),
                                hashlib.sha256(body.encode()).hexdigest(), 1, 40), body, 20)
        receipt = owner.reconcile(0, (memory,), operation_id="initial")
        checkpoint = owner.restore_checkpoint()
        key, flags = self.profile(1)
        profile = flags[1]
        doc = json.loads(profile.read_bytes())
        doc.update(contract="writ-controlled-local-recovery/2", recall={
            "tenant": scope.tenant, "project": scope.project, "store_id": checkpoint.binding.store_id,
            "revision": checkpoint.binding.revision, "state_sha256": checkpoint.state_sha256,
            "operations_sha256": checkpoint.operations_sha256})
        profile.write_text(json.dumps(doc))
        flags[3] = hashlib.sha256(profile.read_bytes()).hexdigest()
        archive, stage = self.root / "cohort.cms", self.root / "cohort"
        stores = [arg for name, src in self.files.items() for arg in ("--" + name, src)]
        capture = ["capture", *stores, "--destination", archive, *flags]
        self.command(*capture, ok=False)
        with closing(sqlite3.connect(path)) as db:
            db.execute("BEGIN IMMEDIATE")
            self.command(*capture, "--recall", path, ok=False)
        captured = self.command(*capture, "--recall", path)
        path.unlink()
        for source in self.files.values():
            source.unlink()
        self.command("restore", "--archive", archive, "--archive-sha256", captured["archive_sha256"],
                     "--destination", stage, "--key", key, *flags)
        recovered = SQLiteRecall(stage / "recall", scope, "generation-1")
        self.assertEqual(recovered.verify_restore_candidate(checkpoint), checkpoint)
        self.assertEqual(recovered.read_operation_receipt("initial"), receipt)
        self.assertEqual(recovered.read_view(scope, 10).get("entry"), memory)
        with closing(sqlite3.connect(stage / "recall")) as db:
            db.execute("DELETE FROM recall_operation WHERE id='initial'")
            db.commit()
        self.command("restore", "--archive", archive, "--archive-sha256", captured["archive_sha256"],
                     "--destination", stage, "--key", key, *flags, ok=False)


if __name__ == "__main__":
    unittest.main()
