"""Actual local J-3 service and separate credential, step-up and key custodian CLI exercise."""
from contextlib import ExitStack, closing
import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT=Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY",Path(__file__).resolve().parents[1])).resolve()
CLI=os.environ.get("WRIT_TEST_MANAGEMENT") or (ROOT/"bin/writ-manage-local" if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else None)
SERVICE=os.environ.get("WRIT_TEST_SERVICE") or (ROOT/"bin/writ-serviced" if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else None)


def stop(process):
    if process.poll() is None:
        process.terminate()
    process.wait(timeout=10)


def wait_socket(path, process):
    for _ in range(200):
        if path.exists():
            return
        if process.poll() is not None:
            raise AssertionError("owner stopped before listening")
        time.sleep(.025)
    raise AssertionError("owner startup timed out")


@unittest.skipUnless(CLI and SERVICE and sys.platform=="linux","requires native Linux broker and management CLI")
class KeyCustody(unittest.TestCase):
    def test_actual_scoped_rotation_and_revocation(self):
        with ExitStack() as stack:
            # The actual J-3 store requires a service-owned private parent chain.
            work=Path(stack.enter_context(TemporaryDirectory(prefix="writ-keys-",dir=os.environ.get("WRIT_TEST_CUSTODY_PARENT",Path.home()))))
            uid, gid=os.getuid(),os.getgid()
            self.assertTrue(uid and gid)
            keys=work/"keys"
            keys.mkdir(mode=0o700)
            def provision(label,initial):
                material=secrets.token_hex(32)
                f=keys/("permit_"+label+".json")
                f.write_text(json.dumps({"contract":"writ-key/1","key_id":"permit/"+label,"purpose":"permit",
                             "not_before":"2020-01-01T00:00:00Z" if initial else "2021-01-01T00:00:00Z",
                             "not_after":"2090-01-01T00:00:00Z","material":material}))
                f.chmod(0o600)
                return material
            canaries=[provision("first",True),provision("foreign",True)]
            config=work/"service.json"
            config.write_text(json.dumps({"contract":"writ-service-config/1","service":{"uid":uid,"gid":gid},
                "identities":{"agent_uids":[4000001],"desktop_uids":[4000100],"job_uid":4000200},
                "ledger":str(work/"ledger"),"snapshots":str(work/"snapshots"),"keys":{"dir":str(keys)},
                "sockets":{"host":str(work/"host.sock"),"admin":str(work/"admin.sock")},
                "host_bindings":[{"uid":4000001,"tenant_id":"tenant","project_id":"project","principal_id":"agent:test",
                 "roles":["agent"],"adapter_id":"adapter-test","ingress_key_id":"ingress/primary"}],"admin_uids":[uid]}))
            # Same credential-reducing invocation as the supported native installation rehearsal.
            broker=[str(SERVICE)]
            if set(os.getgroups())-{gid}:
                broker=["sudo","-n","--","setpriv",f"--reuid={uid}",f"--regid={gid}","--clear-groups",*broker]
            subprocess.run([*broker,"--init","--config",config],capture_output=True,check=True,timeout=10)
            server=subprocess.Popen([*broker,"--config",config],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            stack.callback(stop,server)
            wait_socket(work/"admin.sock",server)
            canaries.append(provision("second",False))
            def dbfile(name):
                db=stack.enter_context(closing(sqlite3.connect(work/name)))
                (work/name).chmod(0o600)
                return db
            with closing(sqlite3.connect((work/"ledger").as_uri()+"?mode=ro",uri=True)) as ledger:
                ledger_id=ledger.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone()[0]
            identity=dbfile("identity")
            sql=ROOT/"m6/management/src"
            for name in ("identity","installation_admins","memory_stewards","knowledge_operators","knowledge_curators","local_administration"):
                identity.executescript((sql/(name+".sql")).read_text())
            now=int(time.time())
            token=secrets.token_bytes(32)
            credential=work/"credential"
            credential.write_bytes(token); credential.chmod(0o600)
            fingerprint="sha256:"+hashlib.sha256(token).hexdigest()
            identity.execute("INSERT INTO principals VALUES('alice','management',1)")
            identity.execute("INSERT INTO credentials VALUES(?,'alice',?,?,0)",(fingerprint,now-5,now+600))
            identity.execute("INSERT INTO scoped_grants VALUES('alice','tenant','project','viewer')")
            identity.execute("INSERT INTO local_admin_installation VALUES(1,'site','generation','tenant')")
            identity.execute("INSERT INTO installation_admins VALUES('site','tenant','project','alice')")
            identity.commit()
            custody=dbfile("custody")
            custody.executescript((ROOT/"m9/key_custody.sql").read_text())
            custody.execute("INSERT INTO key_installation VALUES(1,'site','generation',?,?,?,1)",(ledger_id,str(work/"admin.sock"),uid))
            custody.executemany("INSERT INTO key_assignment VALUES(?,'tenant',?,60,NULL,NULL)", [
                ("permit/first","project"),("permit/second","project"),("permit/foreign","other")])
            custody.commit()
            verifier=dbfile("stepup")
            verifier.executescript((ROOT/"m9/administration_authority.sql").read_text())
            verifier.execute("INSERT INTO administration_authority VALUES(1,'stepup','test-issuer','1',1)")
            verifier.commit()
            endpoint=work/"keys.sock"
            custodian=subprocess.Popen([sys.executable,"-E","-s","-S","-B",ROOT/"m9/key_custody.py","--identity-db",work/"identity",
                "--catalog",work/"custody","--socket",endpoint,"--installation","site","--generation","generation",
                "--client-uid",str(uid),"--stepup",work/"stepup","test-issuer","1"],stderr=subprocess.PIPE)
            stack.callback(stop,custodian); stack.callback(custodian.stderr.close)
            wait_socket(endpoint,custodian)
            env=os.environ | {"WRIT_KEY_OWNER_SOCKET":str(endpoint),"WRIT_KEY_OWNER_UID":str(uid),
                              "WRIT_MANAGEMENT_IDENTITY_DB":str(work/"identity")}
            def call(operation, project="project", cli=CLI, **fields):
                req={"version":"/manage/v1","scope":{"tenant":"tenant","project":project},"installation":"site","operation":operation,**fields}
                proc=subprocess.run([cli,"keys",work/"management",credential],input=json.dumps(req),text=True,capture_output=True,env=env,timeout=10)
                for secret in canaries:
                    self.assertNotIn(secret,proc.stdout+proc.stderr)
                return json.loads(proc.stdout)
            def listed():
                ret=call("keys.list")
                self.assertTrue(ret["ok"],ret)
                return {v["key_id"]:v["status"] for v in ret["result"]["keys"]}
            self.assertEqual(listed(),{"permit/first":"active","permit/second":"unknown"})
            public=ROOT/"bin/writ"
            if "WRIT_TEST_NATIVE_DELIVERY" in os.environ:
                self.assertEqual(call("keys.list",cli=public),call("keys.list"))
            request={"version":"/manage/v1","scope":{"tenant":"tenant","project":"project"},"installation":"site","operation":"keys.list"}
            page=subprocess.run([CLI,"keys",work/"management",credential,"--html"],input=json.dumps(request),env=env,
                                capture_output=True,text=True,check=True)
            self.assertIn("permit/first",page.stdout)
            self.assertNotIn("permit/foreign",page.stdout)
            for secret in canaries:
                self.assertNotIn(secret,page.stdout)
            self.assertFalse(call("keys.list",project="other")["ok"])
            pair_path = Path(__file__).parent/"management/tests/paired_cli.py"
            spec = importlib.util.spec_from_file_location("writ_key_browser_test", pair_path)
            paired = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(paired)
            stack.enter_context(patch.dict(os.environ, env))
            exchange, origin, csrf = stack.enter_context(paired.open_session(
                CLI, work/"management", credential, {"tenant":"tenant", "project":"project"}))

            def form(path, fields, status=200):
                code, content = exchange("POST", path, urlencode({"csrf":csrf, **fields}),
                    {"Origin":origin, "Content-Type":"application/x-www-form-urlencoded"})
                self.assertEqual(code, status, path)
                for private in [*canaries, "permit/foreign"]:
                    self.assertNotIn(private.encode(), content)
                return content

            key_list = form("/view/keys-list", {"installation":"site"})
            self.assertIn(b"permit/first", key_list)
            paired.capture_owner_screen("keys-list", "read", key_list)
            def change(op, idem, **fields):
                args={"idempotency_key":idem,**fields}
                shown=call(op,preview=True,**args)
                self.assertTrue(shown["ok"],shown)
                pin=shown["result"]["preview_digest"]
                route = op.replace(".", "-")
                preview = form("/view/"+route, {"installation":"site", **args})
                def retained(name):
                    return html.unescape(re.search(rb'name="'+name.encode()+rb'" value="([^"]+)"', preview)[1].decode())
                approved = {"review":retained("review"), "signature":retained("signature")}
                self.assertEqual(json.loads(approved["review"])["body"]["confirmation"],pin)
                paired.capture_owner_screen(route, "review", preview)
                if op == "keys.revoke":
                    form("/apply/"+route, approved|{"typed_confirmation":"wrong"}, 403)
                    approved["typed_confirmation"] = fields["key_id"]
                def apply():
                    return call(op,preview=False,confirmation=pin,**args)
                self.assertFalse(apply()["ok"])
                verifier.execute("INSERT INTO administration_evidence VALUES(?,1,?,?,?,0)", (pin,idem,now-1,now+230))
                verifier.commit()
                self.assertFalse(apply()["ok"])
                custody.execute("INSERT INTO key_release VALUES(?,?,?,?,0)",(pin,now-1,now+230,"custody-"+idem)); custody.commit()
                if op=="keys.rotate":
                    # Lose the owner's response after the real broker has admitted the new
                    # material. The durable pending statement must survive a fresh request.
                    custody.execute("CREATE TRIGGER lose_ack BEFORE UPDATE OF outcome ON key_changes BEGIN SELECT RAISE(ABORT,'lost receipt'); END")
                    custody.commit()
                    self.assertFalse(apply()["ok"])
                    self.assertEqual(listed()["permit/second"],"active")
                    custody.execute("DROP TRIGGER lose_ack"); custody.commit()
                applied_page = form("/apply/"+route, approved)
                self.assertIn(pin.encode(), applied_page)
                paired.capture_owner_screen(route, "receipt", applied_page)
                receipt=apply()
                self.assertTrue(receipt["ok"],receipt)
                self.assertEqual(apply(),receipt)
                req={"version":"/manage/v1","scope":{"tenant":"tenant","project":"project"},"installation":"site",
                     "operation":op,"preview":False,"confirmation":pin,**args}
                parity=subprocess.run([sys.executable,"-I","-B",Path(__file__).parent/"management/tests/paired_cli.py",
                                       CLI,"keys",work/"management",credential],input=json.dumps(req),text=True,
                                       capture_output=True,env=env,timeout=35)
                self.assertEqual(parity.returncode,0,parity.stderr)
                self.assertEqual(json.loads(parity.stdout),receipt)
                return receipt
            self.assertFalse(call("keys.rotate",preview=True,key_id="permit/first",successor_key_id="permit/foreign",idempotency_key="wrong")["ok"])
            change("keys.rotate","roll",key_id="permit/first",successor_key_id="permit/second")
            self.assertEqual(listed(),{"permit/first":"active","permit/second":"active"})
            revoked=change("keys.revoke","finish",key_id="permit/first")
            self.assertEqual(revoked["result"]["status"],"revoked")
            self.assertEqual(listed(),{"permit/first":"revoked","permit/second":"active"})
            identity.execute("UPDATE credentials SET revoked=1 WHERE fingerprint=?",(fingerprint,));identity.commit()
            self.assertFalse(call("keys.list")["ok"])
            self.assertFalse(call("keys.revoke",preview=False,key_id="permit/first",idempotency_key="finish",confirmation=revoked["result"]["preview_digest"])["ok"])
            self.assertEqual(custody.execute("SELECT count(*) FROM key_changes WHERE outcome IS NOT NULL").fetchone(),(2,))
