"""Exercise the installed administration client and the separate credential owner."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", Path(__file__).resolve().parents[1]))
CLI = os.environ.get("WRIT_TEST_MANAGEMENT") or (str(ROOT / "bin/writ-manage-local") if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else None)


@unittest.skipUnless(CLI, "requires the built or staged writ-manage-local")
class InstallationTest(unittest.TestCase):
    def test_owner_transactions_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            owner = root / "identity"
            db = sqlite3.connect(owner)
            sql = ROOT / "m6/management/src"
            for schema in ["identity", "installation_admins", "memory_stewards", "knowledge_curators", "identity_audit_order",
                           "knowledge_operators", "local_administration"]:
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
                                   "--stepup", str(root / "stepup"), "stepup", "v1", "--archive", str(root / "archive"), "archive", "v1"])
            env = os.environ | {"WRIT_ADMIN_OWNER_SOCKET": str(channel), "WRIT_ADMIN_OWNER_UID": str(os.geteuid()),
                            "WRIT_MANAGEMENT_IDENTITY_DB": str(owner)}
            try:
                for _ in range(200):
                    if channel.exists():
                        break
                    self.assertIsNone(proc.poll())
                    time.sleep(.01)

                def call(op, who=admin, scope="project", family="administration", envs=env, **fields):
                    body = {"version": "/manage/v1", "scope": {"tenant": "tenant", "project": scope}, "operation": op}
                    if family == "administration":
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
                db.execute("UPDATE credentials SET revoked=1 WHERE subject='admin'")
                db.commit()
                self.assertFalse(call("admin.project.inspect")["ok"])
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                db.close()
                for attestor in authority.values():
                    attestor.close()


if __name__ == "__main__":
    unittest.main()
