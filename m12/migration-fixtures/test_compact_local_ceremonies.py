"""Exercise the installed stopped-owner hold, signed compaction and readback paths."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

from assemble_distribution import assemble
from stage_legacy_collision import stopped_writer
from sqlite_preflight import SCHEMA_DIR, SCHEMA_FILES, json_bytes


@unittest.skipUnless(sys.platform.startswith("linux"), "native Linux OpenSSL Ed25519 verifier")
class CeremonyRetention(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ledger = self.root / "ledger"
        Path(str(self.ledger)+".owner").touch(mode=0o600)
        self.ident = "a"*32
        config = {"contract":"writ-local-ceremony-retention/1","policy":"local-one-year","tenant":"t",
                  "project":"p","ledger_id":self.ident,"retention_days":365}
        self.keys = {}
        for role in ("hold", "tombstone"):
            key = self.root/(role+".pem")
            subprocess.run(["/usr/bin/openssl","genpkey","-algorithm","ED25519","-out",key],check=True)
            config[role+"_public_der"] = subprocess.check_output(
                ["/usr/bin/openssl","pkey","-in",key,"-pubout","-outform","DER"]).hex()
            self.keys[role] = key
        self.profile = self.root/"profile"
        self.profile.write_bytes(json_bytes(config))
        self.pin=hashlib.sha256(self.profile.read_bytes()).hexdigest()
        self.prefix="audit-retention-v1/"+hashlib.sha256(json_bytes([self.ident,"t","p"])).hexdigest()
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            for name in SCHEMA_FILES:
                db.executescript((SCHEMA_DIR/name).read_text())
            db.execute("INSERT INTO meta VALUES ('ledger_id',?)",(self.ident,))
            db.execute("INSERT INTO time_floor VALUES(1,2000000000,0)")
            for i in range(256):
                self.challenge(db, f"c{i:03}", "refused")
            self.challenge(db,"live","issued")
            self.challenge(db,"replay","consumed")
            self.challenge(db,"start","consumed",op="registration_start")
            self.challenge(db,"o14","refused",code="GRANT_REF_IN_USE")
            db.execute("""INSERT INTO registrations(registration_id,operation,issuer,subject,rp_id,origin,
                    ceremony_state,issued_at,expires_at,status,operator_issuer,operator_subject,
                    operator_session,started_by,client_options)
                VALUES ('registration','enroll','issuer','trainee','rp','origin',zeroblob(8192),
                    '2022-01-01T00:00:00Z','2022-01-01T00:02:00Z','issued','issuer','user',
                    'session','start',x'1977')""")
            db.execute("INSERT INTO audit_refusals(code) VALUES('MISSING_HISTORICAL_SCOPE_AND_TIME')")
            db.commit()
        if delivery:=os.environ.get("WRIT_TEST_NATIVE_DELIVERY"):
            installed=Path(delivery)
        else:
            install=self.root/"operators.tar"
            assemble(Path(__file__).resolve().parents[2],
                     Path(__file__).with_name("legacy-approval-operator-files.json").read_bytes(),install)
            installed=self.root/"installed"
            installed.mkdir()
            with tarfile.open(install) as archive:
                archive.extractall(installed,filter="data")
        self.program=installed/"m12/migration-fixtures/compact_local_ceremonies.py"
        self.range=["--stream","challenge","--after","","--through","c255"]

    def challenge(self, db, ident, status, op="approve", code="DENIED"):
        db.execute("""INSERT INTO challenges VALUES (?,?,zeroblob(8192),'issuer','user','[]',?,'verdict',
            't','p','request','fp','policy',1,'2022-01-01T00:00:00Z','2022-01-01T00:02:00Z',
            'key','rp','origin',?,?,NULL)""", (ident,"digest-"+ident,op,status,code if status=="refused" else None))

    def run_command(self, mode, *flags, ok=True):
        result=subprocess.run([sys.executable,"-E","-B",self.program,mode,"--ledger",self.ledger,
                               "--profile",self.profile,"--profile-sha256",self.pin,*flags],capture_output=True)
        if ok:
            self.assertEqual(result.returncode,0,result.stderr)
        else:
            self.assertNotEqual(result.returncode,0)
            self.assertFalse(result.stdout)
        return result.stdout

    def sign(self, body, role):
        message=self.root/"message"
        message.write_bytes(body)
        sig=self.root/(role+".sig")
        subprocess.run(["/usr/bin/openssl","pkeyutl","-sign","-rawin","-inkey",self.keys[role],
                        "-in",message,"-out",sig],check=True)
        return sig

    def test_retention_checks_holds_age_signature_and_preserves_replay(self):
        self.run_command("prepare",*self.range,ok=False)
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("INSERT INTO meta VALUES(?,?)",(self.prefix+"/admission",self.pin))
            db.commit()
        proposal=self.run_command("prepare",*self.range)
        old=self.sign(proposal,"tombstone")
        case=["--case","investigation","--revision","0","--action","place"]
        held=self.sign(self.run_command("prepare-hold",*case),"hold")
        self.run_command("hold",*case,"--signature",held)
        self.run_command("hold",*case,"--signature",held)
        self.run_command("compact",*self.range,"--signature",old,ok=False)
        case=["--case","investigation","--revision","1","--action","release"]
        released=self.sign(self.run_command("prepare-hold",*case),"hold")
        self.run_command("hold",*case,"--signature",released)
        self.run_command("compact",*self.range,"--signature",old,ok=False)
        sig=self.sign(self.run_command("prepare",*self.range),"tombstone")
        with stopped_writer(self.ledger):
            self.run_command("compact",*self.range,"--signature",sig,ok=False)
        first=self.run_command("compact",*self.range,"--signature",sig)
        self.assertEqual(self.run_command("compact",*self.range,"--signature",sig),first)
        tomb=json.loads(self.run_command("read-tombstone",*self.range))
        self.assertEqual(tomb["message"].encode(),first)
        self.assertEqual(tomb["signature"],sig.read_bytes().hex())
        for low, high in (("k","live"),("q","replay"),("n","o14")):
            self.run_command("prepare","--stream","challenge","--after",low,"--through",high,ok=False)
        reg=["--stream","registration","--after","","--through","registration"]
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("UPDATE time_floor SET floor_s=1640995320")
            db.commit()
        self.run_command("prepare",*reg,ok=False)
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("UPDATE time_floor SET floor_s=2000000000")
            db.commit()
        reg_sig=self.sign(self.run_command("prepare",*reg),"tombstone")
        self.run_command("compact",*reg,"--signature",reg_sig)
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM challenges WHERE length(ceremony_state)=0").fetchone(),(256,))
            self.assertEqual(db.execute("SELECT status, length(ceremony_state),started_by,client_options FROM registrations").fetchone(),
                             ("issued",0,"start",b"\x19\x77"))
            self.assertEqual(db.execute("SELECT count(*) FROM audit_refusals").fetchone(),(1,))
            self.assertGreater(db.execute("PRAGMA freelist_count").fetchone()[0],0)

    def test_global_read_session_denials_require_whole_bound_expired_range(self):
        config = json.loads(self.profile.read_bytes())
        config.update(tenant="*", project="*")
        self.profile.write_bytes(json_bytes(config))
        self.pin = hashlib.sha256(self.profile.read_bytes()).hexdigest()
        self.prefix = "audit-retention-v1/" + hashlib.sha256(json_bytes([self.ident, "*", "*"])).hexdigest()
        start, end = 1, 257
        span = ["--stream", "read-session-begin-denial", "--after", str(start), "--through", str(end)]
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("INSERT INTO meta VALUES(?,?)", (self.prefix + "/admission", self.pin))
            for _ in range(start, end):
                seq = db.execute("INSERT INTO audit_refusals(code) VALUES ('PERMISSION_MISSING')").lastrowid
                db.execute("INSERT INTO meta VALUES (?,?)",
                           (f"read-session-begin-denial-v1/{seq}", "2022-01-01T00:00:00Z"))
            db.execute("UPDATE time_floor SET floor_s=1640995200")
            db.commit()
        self.run_command("prepare", *span, ok=False)
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("UPDATE time_floor SET floor_s=2000000000")
            db.commit()
        self.run_command("prepare", "--stream", "read-session-begin-denial", "--after", "0", "--through", "2", ok=False)
        case = ["--case", "review", "--revision", "0", "--action", "place"]
        self.run_command("hold", *case, "--signature", self.sign(self.run_command("prepare-hold", *case), "hold"))
        self.run_command("prepare", *span, ok=False)
        release = ["--case", "review", "--revision", "1", "--action", "release"]
        self.run_command("hold", *release, "--signature", self.sign(self.run_command("prepare-hold", *release), "hold"))
        statement = self.run_command("prepare", *span)
        sig = self.sign(statement, "tombstone")
        self.assertEqual(self.run_command("compact", *span, "--signature", sig), statement)
        self.assertEqual(self.run_command("compact", *span, "--signature", sig), statement)
        self.assertEqual(json.loads(self.run_command("read-tombstone", *span))["message"].encode(), statement)
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT seq,code FROM audit_refusals").fetchall(),
                             [(1, "MISSING_HISTORICAL_SCOPE_AND_TIME")])
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='read-session-begin-denial-v1/expired-total'")
                             .fetchone(), ("256",))
            next_seq = db.execute("INSERT INTO audit_refusals(code) VALUES ('LATER')").lastrowid
            self.assertEqual(next_seq, end + 1)


if __name__=="__main__":
    unittest.main()
