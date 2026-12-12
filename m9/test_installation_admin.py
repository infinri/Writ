"""Exercise the installed administration client and the separate credential owner."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", Path(__file__).resolve().parents[1]))
CLI = os.environ.get("WRIT_TEST_MANAGEMENT") or (str(ROOT / "bin/writ-manage-local") if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else None)


@unittest.skipUnless(CLI, "requires the built or staged writ-manage-local")
class InstallationTest(unittest.TestCase):
    def test_offline_first_management_administrator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            sql=ROOT/"m6/management/src"
            identity=root/"identity"
            db=sqlite3.connect(identity)
            for name in ("identity","installation_admins","memory_stewards","knowledge_curators",
                         "identity_audit_order","knowledge_operators","local_administration"):
                db.executescript((sql/(name+".sql")).read_text())
            expires=int(time.time())+600
            for subject in ("first","second"):
                secret=secrets.token_bytes(40)
                fp="sha256:"+hashlib.sha256(secret).hexdigest()
                db.execute("INSERT INTO principals VALUES(?,'management',1)",(subject,))
                db.execute("INSERT INTO credentials VALUES(?,?,0,?,0)",(fp,subject,expires))
                db.execute("INSERT INTO scoped_grants VALUES(?,'tenant','project','viewer')",(subject,))
                (root/subject).write_bytes(secret)
                (root/subject).chmod(0o600)
            db.execute("INSERT INTO local_admin_installation VALUES(1,'site','generation','tenant')")
            db.commit()
            def run(subject,confirm=None,project="project"):
                body={"installation":"site","generation":"generation","scope":{"tenant":"tenant","project":project}}
                if confirm is not None:
                    body["confirmation"]=confirm
                result=subprocess.run([CLI,"bootstrap-admin",identity,root/subject,"--apply" if confirm else "--preview"],
                                      input=json.dumps(body),capture_output=True,text=True)
                return json.loads(result.stdout)
            self.assertFalse(run("first",project="other")["ok"])
            previews={name:run(name)["result"] for name in ("first","second")}
            self.assertEqual(previews["first"]["plan"]["subject"],"first")
            self.assertEqual(db.execute("SELECT count(*) FROM installation_admins").fetchone(),(0,))
            self.assertFalse(run("second",previews["first"]["confirmation"])["ok"])
            with ThreadPoolExecutor(2) as pool:
                commits=list(pool.map(lambda name: run(name,previews[name]["confirmation"]),["first","second"]))
            self.assertEqual(sum(r["ok"] for r in commits),1)
            winner=next(r["result"] for r in commits if r["ok"])
            subject=winner["plan"]["subject"]
            self.assertEqual(run(subject,previews[subject]["confirmation"])["result"],winner)
            who=db.execute("SELECT a.subject,a.role FROM installation_grant_sources s JOIN credential_audit a USING(seq) WHERE s.seq=?",
                           (winner["grant_audit_sequence"],)).fetchone()
            self.assertEqual(who,(subject,"installation-admin"))
            db.execute("DELETE FROM installation_admins")
            db.commit()
            self.assertFalse(run(subject,previews[subject]["confirmation"])["ok"])
            self.assertFalse(run("second")["ok"])
            db.close()

    def test_owner_transactions_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            owner = root / "identity"
            db = sqlite3.connect(owner)
            sql = ROOT / "m6/management/src"
            for schema in ["identity", "installation_admins", "memory_stewards", "knowledge_curators", "identity_audit_order",
                           "knowledge_operators", "local_administration", "project_dispositions"]:
                db.executescript((sql / (schema + ".sql")).read_text())
            store = sqlite3.connect(root / "store")
            store.executescript((sql / "store.sql").read_text())
            store.execute("PRAGMA application_id=0x57524431")
            store.execute("PRAGMA user_version=1")
            store.close()
            authority = {}
            for kind in ("stepup", "archive"):
                attestor = sqlite3.connect(root / kind)
                attestor.executescript((ROOT / "m9/administration_authority.sql").read_text())
                attestor.execute("INSERT INTO administration_authority VALUES(1,?,?,?,1)", (kind, kind, "v1"))
                attestor.commit()
                authority[kind] = attestor
            for name in ("retention", "custodian"):
                authority[name] = sqlite3.connect(root / name)
                authority[name].executescript((ROOT / "m9/project_disposition.sql").read_text())
                authority[name].execute("INSERT INTO project_authority VALUES(1,?,'v1',1)", (name,))
                authority[name].commit()
            config = sqlite3.connect(root / "configuration")
            config.executescript((ROOT / "m9/integration_configuration.sql").read_text())
            now = int(time.time())

            def credential(subject):
                token = secrets.token_bytes(40)
                filename = root / subject
                filename.write_bytes(token)
                filename.chmod(0o600)
                db.execute("INSERT INTO credentials VALUES(?,?,?, ?,0)", ("sha256:" + hashlib.sha256(token).hexdigest(), subject, now - 3, now + 600))
                return filename
            db.executemany("INSERT INTO principals VALUES(?,'management',1)", [("admin",), ("foreign",)])
            admin = credential("admin")
            foreign = credential("foreign")
            db.execute("INSERT INTO scoped_grants VALUES('foreign','tenant','prior','viewer')")
            db.execute("INSERT INTO local_admin_installation VALUES(1,'site','generation','tenant')")
            for project in ["project", "prior"]:
                db.execute("INSERT INTO installation_admins VALUES('site','tenant',?,'admin')", (project,))
            db.commit()
            channel = root / "authority.sock"
            proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "m9/installation_admin.py"), "--identity-db", str(owner),
                                   "--socket", str(channel), "--installation", "site", "--generation", "generation", "--client-uid", str(os.geteuid()),
                                   "--stepup", str(root / "stepup"), "stepup", "v1", "--archive", str(root / "archive"), "archive", "v1",
                                   "--retention", str(root / "retention"), "retention", "v1",
                                   "--disposition", str(root / "custodian"), "custodian", "v1"])
            integration_socket = root / "integration.sock"
            installer = subprocess.Popen([
                sys.executable, "-I", ROOT / "m9/installation_admin.py", "--identity-db", owner,
                "--socket", integration_socket, "--installation", "site", "--generation", "generation",
                "--client-uid", str(os.geteuid()), "--integration-catalog", root / "configuration",
            ])
            env = os.environ | {"WRIT_ADMIN_OWNER_SOCKET": str(channel), "WRIT_ADMIN_OWNER_UID": str(os.geteuid()),
                            "WRIT_MANAGEMENT_IDENTITY_DB": str(owner), "WRIT_INTEGRATION_OWNER_SOCKET": str(integration_socket),
                            "WRIT_INTEGRATION_OWNER_UID": str(os.geteuid())}
            try:
                for _ in range(200):
                    if channel.exists() and integration_socket.exists():
                        break
                    self.assertIsNone(proc.poll())
                    time.sleep(.01)

                def call(op, who=admin, scope="project", family="administration", envs=env, **fields):
                    body = {"version": "/manage/v1", "scope": {"tenant": "tenant", "project": scope}, "operation": op}
                    if family in ("administration", "integrations"):
                        body["installation"] = "site"
                    r = subprocess.run([CLI, family, str(root / "store"), str(who)], input=json.dumps(body | fields), text=True, capture_output=True,
                                     env=envs, timeout=8, check=False)
                    return json.loads(r.stdout)

                def preview(op, revision, key, **fields):
                    return call(op, expected_revision=revision, idempotency_key=key, preview=True, **fields)

                def attest(plan):
                    for kind in plan["required_evidence"]:
                        authority[kind].execute("INSERT INTO administration_evidence VALUES(?,1,?,?,?,0)",
                            (plan["preview_digest"], secrets.token_hex(8), now - 1, now + 250))
                        authority[kind].commit()

                def commit(op, revision, key, **fields):
                    plan = preview(op, revision, key, **fields)
                    self.assertTrue(plan["ok"], plan)
                    args = dict(expected_revision=revision, idempotency_key=key, preview=False, confirmation=plan["result"]["preview_digest"])
                    if plan["result"]["required_evidence"]:
                        self.assertFalse(call(op, **args, **fields)["ok"])
                        attest(plan["result"])
                    receipt = call(op, **args, **fields)
                    self.assertTrue(receipt["ok"], receipt)
                    self.assertEqual(call(op, **args, **fields), receipt)
                    return receipt["result"]
                # Invalid input from an admitted Unix peer cannot terminate the owner.
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                    peer.connect(str(channel))
                    catalog = owner.stat()
                    token = admin.read_bytes()
                    peer.sendall(struct.pack(">QQI", catalog.st_dev, catalog.st_ino, len(token))
                                 + token + struct.pack(">I", 2) + b"[]")
                    self.assertFalse(json.loads(peer.makefile("rb").readline())["ok"])
                wrong_db = env | {"WRIT_MANAGEMENT_IDENTITY_DB": str(root / "store")}
                self.assertFalse(call("admin.project.inspect", envs=wrong_db)["ok"])
                self.assertEqual(call("admin.project.inspect", scope="prior")["result"]["records"]["display_name"], "prior")
                self.assertFalse(call("admin.project.inspect", who=foreign)["ok"])
                self.assertFalse(call("admin.project.inspect", scope="other")["ok"])
                self.assertFalse(call("admin.project.inspect", envs=env | {"WRIT_ADMIN_OWNER_UID": str(os.geteuid() + 1)})["ok"])
                self.assertEqual(commit("admin.project.create", 0, "p", display_name="Initial")["revision"], 1)
                self.assertEqual(commit("admin.project.rename", 1, "r", display_name="Renamed")["state"]["display_name"], "Renamed")
                commit("admin.account.create", 2, "a", subject="alice")
                commit("admin.role.grant", 3, "v", subject="alice", role="viewer")
                alice = credential("alice")
                db.commit()
                self.assertTrue(call("identity.credential", who=alice, family="identity")["ok"])
                self.assertFalse(preview("admin.role.grant", 4, "e", subject="alice", role="installation-admin")["ok"])
                self.assertFalse(preview("admin.role.grant", 4, "self", subject="admin", role="publisher")["ok"])
                self.assertFalse(preview("admin.role.grant", 4, "ap", subject="alice", role="approver")["ok"])
                commit("admin.account.disable", 4, "disable", subject="alice")
                self.assertFalse(call("identity.credential", who=alice, family="identity")["ok"])
                self.assertEqual(call("admin.account.inspect", subject="alice")["result"]["records"]["roles"], [])
                commit("admin.account.enable", 5, "enable", subject="alice")
                commit("admin.account.add", 6, "additional", subject="foreign")
                commit("admin.role.grant", 7, "legacy", subject="foreign", role="viewer")
                self.assertTrue(call("identity.credential", who=foreign, family="identity")["ok"])
                commit("admin.role.revoke", 8, "remove", subject="foreign", role="viewer")
                self.assertFalse(call("identity.credential", who=foreign, family="identity")["ok"])
                self.assertTrue(call("identity.credential", who=foreign, family="identity", scope="prior")["ok"])
                commit("admin.role.grant", 9, "again", subject="alice", role="viewer")
                args = dict(expected_revision=10, preview=False, idempotency_key="archive")
                review = preview("admin.project.archive", 10, "archive")["result"]
                plan = review["preview_digest"]
                self.assertFalse(call("admin.project.archive", **args, confirmation=plan)["ok"])
                attest(review)
                for field, invalid, valid in [
                    ("valid_from", now - 301, now - 1), ("revoked", 1, 0), ("head", 2, 1),
                ]:
                    stepup = authority["stepup"]
                    stepup.execute(f"UPDATE administration_evidence SET {field}=? WHERE statement=?", (invalid, plan))
                    stepup.commit()
                    self.assertFalse(call("admin.project.archive", **args, confirmation=plan)["ok"])
                    stepup.execute(f"UPDATE administration_evidence SET {field}=? WHERE statement=?", (valid, plan))
                    stepup.commit()
                archive = authority["archive"]
                archive.execute("UPDATE administration_authority SET generation='other'")
                archive.commit()
                self.assertFalse(call("admin.project.archive", **args, confirmation=plan)["ok"])
                archive.execute("UPDATE administration_authority SET generation='v1'")
                archive.commit()
                self.assertFalse(call("admin.project.archive", **args, confirmation="wrong")["ok"])
                # An audit write fault leaves the project and its original role usable.
                db.execute("CREATE TRIGGER test_fault BEFORE INSERT ON local_admin_changes BEGIN SELECT RAISE(ABORT,'fault'); END")
                db.commit()
                self.assertFalse(call("admin.project.archive", **args, confirmation=plan)["ok"])
                self.assertTrue(call("identity.credential", who=alice, family="identity")["ok"])
                db.execute("DROP TRIGGER test_fault")
                db.commit()
                with ThreadPoolExecutor(max_workers=2) as workers:
                    copies = list(workers.map(lambda _: call("admin.project.archive", **args, confirmation=plan), range(2)))
                self.assertTrue(copies[0]["ok"], copies)
                self.assertEqual(copies[0], copies[1])
                self.assertFalse(call("identity.credential", who=alice, family="identity")["ok"])
                self.assertTrue(call("identity.credential", who=foreign, family="identity", scope="prior")["ok"])
                history = call("admin.change.history", after=0)["result"]["records"]
                self.assertEqual(len(history), 11)
                self.assertEqual([row["purpose"] for row in history[-1]["evidence"]], ["stepup", "archive"])
                self.assertEqual(history[-1]["audit_record"], copies[0]["result"]["audit_record"])
                self.assertFalse(preview("admin.project.rename", 11, "blocked", display_name="invalid")["ok"])
                retention = authority["retention"]
                custodian = authority["custodian"]
                evidence = "sha256:" + hashlib.sha256(b"verified owner receipt").hexdigest()
                retention.execute("INSERT INTO project_retention VALUES('tenant','project',1,?,1,0,?,?,?)",
                                  (evidence, now - 1, now - 2, now + 250))
                for kind in ("security-audit", "knowledge-memory"):
                    retention.execute("INSERT INTO project_owner_roster VALUES('tenant','project',1,'custodian','v1',?)",
                                      (kind,))
                retention.commit()
                def eligibility():
                    return call("admin.project.deletion_impact")["result"]["records"]["disposition"]
                self.assertFalse(eligibility()["eligible"])
                for kind, outcome in [("security-audit", "preserved-by-owner"), ("knowledge-memory", "erased")]:
                    custodian.execute("""INSERT INTO project_data_disposition
                        VALUES('tenant','project',1,?,?,?, ?,0,0,?,?,?)""",
                        (kind, evidence, evidence, outcome, now - 1, now - 2, now + 250))
                custodian.commit()
                self.assertTrue(eligibility()["eligible"])
                deletion = preview("admin.project.delete", 11, "retire")["result"]
                attest(deletion)
                erase = {"expected_revision": 11, "idempotency_key": "retire", "preview": False,
                         "confirmation": deletion["preview_digest"], "typed_confirmation": "delete tenant/project"}
                for field, changed, original in [("legal_hold", 1, 0), ("eligible_at", now + 90, now - 1), ("complete", 0, 1)]:
                    retention.execute(f"UPDATE project_retention SET {field}=?", (changed,))
                    retention.commit()
                    self.assertFalse(eligibility()["eligible"])
                    self.assertFalse(call("admin.project.delete", **erase)["ok"])
                    retention.execute(f"UPDATE project_retention SET {field}=?", (original,))
                    retention.commit()
                for statement, restored in [
                    ("UPDATE project_data_disposition SET open_reference=1", "UPDATE project_data_disposition SET open_reference=0"),
                    ("UPDATE project_data_disposition SET held=1", "UPDATE project_data_disposition SET held=0"),
                    ("UPDATE project_authority SET head=2", "UPDATE project_authority SET head=1"),
                    ("UPDATE project_data_disposition SET outcome='erased' WHERE class='security-audit'",
                     "UPDATE project_data_disposition SET outcome='preserved-by-owner' WHERE class='security-audit'"),
                ]:
                    custodian.execute(statement)
                    custodian.commit()
                    self.assertFalse(call("admin.project.delete", **erase)["ok"])
                    custodian.execute(restored)
                    custodian.commit()
                self.assertFalse(call("admin.project.delete", **(erase | {"typed_confirmation": "wrong"}))["ok"])
                spec = importlib.util.spec_from_file_location("writ_admin_browser_test",
                    Path(__file__).parent/"management/tests/paired_cli.py")
                paired = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(paired)
                scope = {"tenant":"tenant", "project":"project"}
                with patch.dict(os.environ,env), paired.open_session(
                        CLI, root/"store", admin, scope, home_path="/administration") as (exchange, origin, csrf):
                    def page(route, fields, expected_status):
                        code, content = exchange("POST", route, urlencode({"csrf":csrf, **fields}),
                            {"Origin":origin, "Content-Type":"application/x-www-form-urlencoded"})
                        self.assertEqual(code,expected_status)
                        return content
                    shown = page("/view/project-delete",
                                 {"installation":"site","expected_revision":"11","idempotency_key":"retire"},200)
                    def hidden(name):
                        return html.unescape(re.search(rb'name="'+name.encode()+rb'" value="([^"]+)"',shown)[1].decode())
                    approved = {"review":hidden("review"), "signature":hidden("signature")}
                    self.assertEqual(json.loads(approved["review"])["body"]["confirmation"],deletion["preview_digest"])
                    paired.capture_owner_screen("project-delete","review",shown)
                    page("/apply/project-delete", approved|{"typed_confirmation":"wrong"}, 403)
                    saved = page("/apply/project-delete", approved|{"typed_confirmation":"delete tenant/project"}, 200)
                    self.assertIn(b"deleted", saved)
                    paired.capture_owner_screen("project-delete","receipt",saved)
                receipt = call("admin.project.delete", **erase)
                self.assertTrue(receipt["ok"], receipt)
                self.assertEqual(call("admin.project.delete", **erase), receipt)
                self.assertTrue(call("admin.project.inspect")["result"]["records"]["deleted"])
                self.assertFalse(preview("admin.project.create", 12, "reuse", display_name="Reuse")["ok"])
                self.assertEqual(len(call("admin.change.history", after=0)["result"]["records"]), 12)
                self.assertIsNone(db.execute("SELECT 1 FROM scoped_grants WHERE project='project'").fetchone())
                self.assertTrue(call("identity.credential", who=foreign, family="identity", scope="prior")["ok"])

                # The installer has its own OS channel and read-only access to current role grants.
                staged = root / "reviewed-hook.json"
                if os.environ.get("WRIT_TEST_REVIEWED_HOOK"):
                    hook = os.environ["WRIT_TEST_REVIEWED_HOOK"]
                    payload = subprocess.check_output([hook, "--registration", hook, str(root)])
                    self.assertEqual(set(json.loads(payload)["hooks"]), {"PreToolUse", "PermissionRequest"})
                else:
                    payload = b'{"hooks":{"PreToolUse":[]}}'
                staged.write_bytes(payload)
                selection = "sha256:" + hashlib.sha256(payload).hexdigest()
                destination = root / "installed-settings.json"
                config.execute("""INSERT INTO integration_binding VALUES
                    (1,'site','generation','tenant','prior','claude','advisory-hook',?,'absent')""", (str(destination),))
                config.execute("INSERT INTO integration_candidate VALUES(1,?,?,1)", (selection, str(staged)))
                config.commit()
                def integration(op, **fields):
                    return call(op, who=foreign, scope="prior", family="integrations", name="claude", **fields)
                self.assertFalse(integration("integration.inspect")["ok"])
                commit("admin.role.grant", 0, "integrations", scope="prior", subject="foreign", role="integration-admin")
                inspect = integration("integration.inspect")
                self.assertEqual(inspect["result"]["candidates"], [selection], inspect)
                self.assertFalse(call("integration.inspect", who=foreign, scope="project", family="integrations", name="claude")["ok"])
                request = {"expected_revision": 0, "digest": selection, "idempotency_key": "setup"}
                previewed = integration("integration.select", **request, preview=True)["result"]
                apply = request | {"preview": False, "confirmation": previewed["preview_digest"]}
                commit("admin.role.revoke", 1, "suspend", scope="prior", subject="foreign", role="integration-admin")
                self.assertFalse(integration("integration.select", **apply)["ok"])
                commit("admin.role.grant", 2, "resume", scope="prior", subject="foreign", role="integration-admin")
                staged.write_bytes(b"changed at source")
                self.assertFalse(integration("integration.select", **apply)["ok"])
                self.assertFalse(destination.exists())
                staged.write_bytes(payload)
                destination.write_bytes(b"unrelated host settings")
                self.assertFalse(integration("integration.select", **apply)["ok"])
                self.assertEqual(destination.read_bytes(), b"unrelated host settings")
                destination.unlink()
                done = integration("integration.select", **apply)
                self.assertTrue(done["ok"], done)
                self.assertEqual(done, integration("integration.select", **apply))
                self.assertEqual(destination.read_bytes(), payload)
                observed = integration("integration.inspect")["result"]
                self.assertEqual(observed["last_delivered"], [1, selection])
                self.assertEqual(observed["observed"], "matches recorded delivery")
                db.execute("UPDATE credentials SET revoked=1 WHERE subject='admin'")
                db.commit()
                self.assertFalse(call("admin.project.inspect")["ok"])
            finally:
                installer.terminate()
                installer.wait(timeout=5)
                config.close()
                proc.terminate()
                proc.wait(timeout=5)
                db.close()
                for attestor in authority.values():
                    attestor.close()


if __name__ == "__main__":
    unittest.main()
