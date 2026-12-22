"""Exercise the installed owner images and their common cut with the original broker capture."""
from contextlib import closing, ExitStack
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import unittest
from zipfile import ZipFile

import test_recover_local_stores as local
from management_recovery import checkpoint_db
from owner_recovery import SCHEMAS, verify

ROOT=Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY",Path(__file__).resolve().parents[2])).resolve()
OP=[sys.executable,"-E","-s","-S","-B",ROOT/"m12/migration-fixtures/owner_recovery.py"]


def file_digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def private_json(p,obj):
    p.write_text(json.dumps(obj,sort_keys=True));p.chmod(0o600)
    return file_digest(p)


class SeparateOwners(unittest.TestCase):
    def test_staged_catalogs_require_the_selected_owner_and_state(self):
        for kind, (application, schema) in SCHEMAS.items():
            with self.subTest(kind=kind), closing(sqlite3.connect(":memory:")) as db:
                db.executescript((ROOT / schema).read_text())
                db.execute(f"PRAGMA application_id={application}")
                db.execute("PRAGMA user_version=1")
                profile = {"kind": kind, "logical_sha256": checkpoint_db(db)}
                verify(db, profile)
                with self.assertRaisesRegex(ValueError, "catalog state differs"):
                    verify(db, profile | {"logical_sha256":"0" * 64})
                db.execute("PRAGMA application_id=0")
                with self.assertRaisesRegex(ValueError, "catalog owner differs"):
                    verify(db, profile)

    @unittest.skipUnless(sys.platform.startswith("linux"), "installed Linux SO_PEERCRED and OpenSSL CMS recovery")
    def test_common_capture_and_independent_stages(self):
        case=local.ControlledRecovery()
        case.setUp()
        self.addCleanup(case.doCleanups)
        work=case.root
        primary_key, primary=case.profile(1)
        sources=[arg for name,db in case.files.items() for arg in ("--"+name,db)]
        cut="ab"*32
        members=[]
        images=[]
        with ExitStack() as stack:
            for n,(kind,(app,sql)) in enumerate(SCHEMAS.items(),2):
                directory=work/kind
                directory.mkdir(mode=0o700)
                original=directory/"catalog"
                db=stack.enter_context(closing(sqlite3.connect(original)))
                db.executescript((ROOT/sql).read_text())
                if kind=="key-custody":
                    db.execute("INSERT INTO key_installation VALUES(1,'site','v',?,'/private/owner.sock',1000,1)",(case.ledger_id,))
                elif kind=="installer-integration":
                    db.execute("INSERT INTO integration_binding VALUES(1,'site','v','tenant','project','hook','advisory-hook','/private/path','absent')")
                elif kind=="project-disposition":
                    db.execute("INSERT INTO project_authority VALUES(1,'retention','v',1)")
                else:
                    db.execute("INSERT INTO contract_owner VALUES(1,'tenant','project',0)")
                    db.execute("PRAGMA application_id="+str(app))
                    db.execute("PRAGMA user_version=1")
                db.commit()
                original.chmod(0o600)
                held, opts=case.profile(n)
                cert=opts[-1]
                profile=directory/"profile"
                pin=private_json(profile,{"contract":"writ-owned-catalog-recovery/1","name":kind,"kind":kind,
                     "cut":cut,"logical_sha256":checkpoint_db(db),"recipient_sha256":file_digest(cert),"max_bytes":2000000})
                common=["--profile",profile,"--profile-sha256",pin,"--scratch",directory,"--recipient",cert]
                endpoint=directory/"cut.sock"
                encrypted=directory/"sealed"
                proc=subprocess.Popen([*OP,"capture",*common,"--database",original,"--destination",encrypted,
                    "--socket",endpoint,"--coordinator-uid",str(os.getuid()),"--timeout","30"],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                stack.callback(proc.stderr.close);stack.callback(proc.stdout.close)
                stack.callback(lambda p=proc: (p.kill(),p.wait()) if p.poll() is None else None)
                for _ in range(120):
                    if endpoint.exists() or proc.poll() is not None: break
                    time.sleep(.025)
                self.assertTrue(endpoint.exists())
                members.append({"name":kind,"uid":os.getuid(),"socket":str(endpoint),"profile_sha256":pin})
                images.append((proc,original,held,common,encrypted,checkpoint_db(db),directory))
                db.close()
            plan=work/"cut.plan"
            pin=private_json(plan,{"contract":"writ-separated-owner-cut/1","primary_kind":"local",
                "primary_profile_sha256":primary[3],"cut":cut,"owners":members})
            receipt=work/"cut.json"
            archive=work/"primary.cms"
            start=time.monotonic_ns()
            result=subprocess.run([*OP,"coordinate","--profile",plan,"--profile-sha256",pin,"--scratch",work,
                 "--destination",receipt,"--timeout","30","--",*primary,*sources,"--destination",archive],capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout)["cut_sha256"],file_digest(receipt))
            proof=json.loads(receipt.read_bytes())
            self.assertEqual(proof["primary"]["archive_sha256"],file_digest(archive))
            for proc,original,*_ in images:
                _,err=proc.communicate(timeout=5)
                self.assertEqual(proc.returncode,0,err)
                original.unlink()
            for source in case.files.values():
                source.unlink()
            loss=time.monotonic_ns()
            case.command("restore",*primary,"--archive",archive,"--archive-sha256",file_digest(archive),
                         "--key",primary_key,"--destination",work/"primary-stage")
            checks=[]
            for index,(_,_,key,common,cipher,sig,directory) in enumerate(images):
                target=directory/"inert-stage.zip"
                restore=[*OP,"stage",*common,"--archive",cipher,"--archive-sha256",file_digest(cipher),
                    "--key",key,"--destination",target,"--cut-receipt",receipt,"--cut-sha256",file_digest(receipt)]
                verified=subprocess.run(restore,capture_output=True)
                self.assertEqual(verified.returncode,0,verified.stderr)
                self.assertEqual(json.loads(verified.stdout)["logical_sha256"],sig)
                with ZipFile(target) as inert:
                    self.assertEqual(inert.namelist(),["profile.sha256","owner.sqlite"])
                    restored=directory/"inspect"
                    restored.write_bytes(inert.read("owner.sqlite"))
                    with closing(sqlite3.connect(restored.as_uri()+"?immutable=1",uri=True)) as check:
                        self.assertEqual(checkpoint_db(check),sig)
                checks.append((restore,index,target))
            recovered=time.monotonic_ns()
            print(json.dumps({"capture_start_to_source_loss_ms":round((loss-start)/1e6,2),
                              "source_loss_to_verified_seven_member_stage_ms":round((recovered-loss)/1e6,2)}))
            for restore,index,target in checks:
                self.assertEqual(subprocess.run(restore,capture_output=True).returncode,0)
                wrong=restore.copy()
                wrong[wrong.index("--key")+1]=images[(index+1)%len(images)][2]
                wrong[wrong.index("--destination")+1]=target.with_name("wrong.zip")
                self.assertNotEqual(subprocess.run(wrong,capture_output=True).returncode,0)
                self.assertFalse(target.with_name("wrong.zip").exists())
