"""Exercise the shipped TLS management process with disposable session and scope owners."""
import html
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

SOURCE=Path(__file__).resolve().parents[1]
DELIVERY=Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", SOURCE))
spec=importlib.util.spec_from_file_location("writ_browser",DELIVERY/"m9/browser_management.py")
browser=importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)

def check_cli_api_parity(case, request, headers, config, credential, scope):
    """Compare actual CLI and HTTPS responses against the same current owners."""
    cli = DELIVERY / "bin/writ" if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else config.management
    env = {**os.environ, "WRIT_MANAGEMENT_IDENTITY_DB": str(config.identity_db)}
    cases = [
        ("operations", "control.health", {}),
        ("audit", "audit.search", {"action_kind": "draft.create"}),
        ("approvals", "approval.channel", {}),
        ("policy", "get", {"draft": {"id": "trial", "revision": 1}}),
        ("policy", "validate", {"draft": {"id": "trial", "revision": 1}}),
        ("contracts", "contracts.browse", {}),
        ("contracts", "contracts.inspect", {"contract_id": "action-request"}),
        ("audit", "audit.explain", {"event_id": "draft-1"}),
        ("operations", "integration.coverage", {"adapter": "tested-adapter"}),
        ("policy", "simulate", {"draft": {"id":"trial", "revision":1},
          "corpus":[{"kind":"synthetic.inspect","resource":"synthetic:tenant/project/inventory/report"}]}),
        ("identity", "identity.credential", {}),
        ("search", "control.search", {"query": "trial", "limit": 10}),
    ]
    for family, operation, fields in cases:
        with case.subTest(parity=operation):
            body = json.dumps({"version": "/manage/v1", "scope": scope, "operation": operation, **fields})
            start = int(time.time())
            headless = subprocess.run([cli, family, config.management_db, credential], input=body,
                                      text=True, capture_output=True, env=env, timeout=8)
            code, _, response = request("POST", "/manage/v1/" + family, body, **headers)
            case.assertEqual(headless.returncode, 0, headless.stdout)
            case.assertEqual(code, 200, response)
            direct, remote = json.loads(headless.stdout), json.loads(response)
            case.assertTrue(direct["ok"])
            clock_field = {"control.health": "observed_at", "identity.credential": "last_used"}.get(operation)
            if clock_field:
                for report in (direct, remote):
                    sampled = report["result"].pop(clock_field)
                    case.assertLessEqual(start, sampled)
                    case.assertLessEqual(sampled, int(time.time()))
            case.assertEqual(direct, remote)


class BrowserTest(unittest.TestCase):
    @unittest.skipUnless("WRIT_TEST_MANAGEMENT" in os.environ, "requires built or staged writ-manage-local")
    def test_issuer_identity_and_origin_order_browser_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=sqlite3.connect(root/"identity")
            sql=DELIVERY/"m6/management/src"
            for name in ["identity","installation_admins","memory_stewards","knowledge_curators","identity_audit_order","knowledge_operators","local_administration","project_dispositions"]:
                db.executescript((sql/(name+".sql")).read_text())
            expires=int(time.time())+600
            token=secrets.token_bytes(48)
            fp=browser.digest(token)
            db.executescript("INSERT INTO principals VALUES('reader','management',1);INSERT INTO scoped_grants VALUES('reader','tenant','project','viewer');")
            db.execute("INSERT INTO credentials VALUES(?,'reader',0,?,0)",(fp,expires))
            db.commit()
            db.execute("INSERT INTO local_admin_installation VALUES(1,'site','selected','tenant')")
            db.commit()
            channel = root / "admin.sock"
            process = subprocess.Popen([
                sys.executable, "-I", DELIVERY/"m9/installation_admin.py",
                "--identity-db", root/"identity", "--socket", channel,
                "--installation", "site", "--generation", "selected", "--client-uid", str(os.geteuid()),
            ])
            self.addCleanup(process.wait, 5)
            self.addCleanup(process.terminate)
            for _ in range(200):
                if channel.exists():
                    break
                self.assertIsNone(process.poll())
                time.sleep(.01)
            integration_db = root / "integration-owner"
            installer_db = sqlite3.connect(integration_db)
            installer_db.executescript((DELIVERY / "m9/integration_configuration.sql").read_text())
            staged = root / "registration.json"
            staged.write_bytes(b'{"hooks":{"PreToolUse":[]}}')
            selected = browser.digest(staged.read_bytes())
            target = root / "settings.json"
            installer_db.execute("""INSERT INTO integration_binding VALUES
                (1,'site','selected','tenant','project','claude','advisory-hook',?,'absent')""", (str(target),))
            installer_db.execute("INSERT INTO integration_candidate VALUES(1,?,?,1)", (selected, str(staged)))
            installer_db.commit()
            installer_db.close()
            installer_socket = root / "integrations.sock"
            integration_owner = subprocess.Popen([
                sys.executable, "-I", DELIVERY/"m9/installation_admin.py", "--identity-db", root/"identity",
                "--socket", installer_socket, "--installation", "site", "--generation", "selected",
                "--client-uid", str(os.geteuid()), "--integration-catalog", integration_db,
            ])
            self.addCleanup(integration_owner.wait, 5)
            self.addCleanup(integration_owner.terminate)
            credential=root/fp[7:]
            credential.write_bytes(token)
            credential.chmod(0o600)
            store=sqlite3.connect(root/"owner")
            store.executescript((sql/"store.sql").read_text())
            store.execute("PRAGMA application_id=0x57524431")
            store.execute("PRAGMA user_version=1")
            store.close()
            issuer=sqlite3.connect(root/"issuer")
            issuer.executescript((DELIVERY/"m9/management/src/browser_session.sql").read_text())
            issuer.execute("INSERT INTO browser_issuer VALUES(1,'login','local')")
            cookie=secrets.token_hex(32)
            issuer.execute("INSERT INTO browser_sessions VALUES(?,'reader','tenant','project',?,0,?,0)",
                           (browser.digest(cookie.encode()),fp,expires))
            issuer.commit()
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1",
                "-out",root/"cert","-keyout",root/"key"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            config=SimpleNamespace(cert=root/"cert",key=root/"key",issuer_db=root/"issuer",identity_db=root/"identity",
                    issuer="login",generation="local",management_db=root/"owner",management=Path(os.environ["WRIT_TEST_MANAGEMENT"]),
                    credentials=root,assets=DELIVERY/"m9/ui_assets",port=0)
            observer=sqlite3.connect(root/"observations")
            observer.executescript((DELIVERY/"m9/management/src/operations_catalog.sql").read_text())
            observer.executescript((DELIVERY/"m9/management/src/operations_observations.sql").read_text())
            observer.execute("INSERT INTO installation_observer VALUES(1,'monitor','head')")
            sample_time=int(time.time())
            attestation=browser.digest(b"scoped owner observation")
            for project,adapter in [("project","trial-host"),("other","trial-private")]:
                observer.execute("INSERT INTO observed_integrations VALUES('tenant',?,?,'local-host','release',?,?,?)",
                                 (project,adapter,attestation,sample_time,sample_time+600))
            observer.execute("INSERT INTO component_health VALUES('tenant','project','kernel','HEALTHY',?,2,?)",(sample_time-300,attestation))
            observer.execute("INSERT INTO component_health VALUES('tenant','project','broker','HEALTHY',?,30,?)",(sample_time,attestation))
            service = {"contract":"writ-service-config/1","sockets":{"activation":"systemd"},
                       "host_bindings":[{"tenant_id":"tenant","project_id":"project"}],"approval":{"port":8844}}
            service_path = root/"service.json"
            service_path.write_text(json.dumps(service))
            service_digest = browser.digest(service_path.read_bytes())
            observer.execute("INSERT INTO admitted_approval_channels VALUES('tenant','project',?,?,?,?)",
                             (service_digest,attestation,sample_time,sample_time+600))
            observer.commit()
            coverage = SOURCE / "docs/contracts/proposed/examples/host-coverage.valid.json"
            subprocess.run([
                sys.executable, "-I", DELIVERY / "m9/collect_operations.py",
                "--observer", root/"observations", "--owner", "monitor", "--generation", "head",
                "--tenant", "tenant", "--project", "project", "coverage", "--adapter", "tested-adapter",
                "--source", coverage, "--source-digest", browser.digest(coverage.read_bytes()), "--valid-until", str(expires),
            ], check=True, stdout=subprocess.DEVNULL)
            settings={"WRIT_OPERATIONS_DB":str(root/"observations"),"WRIT_OPERATIONS_OWNER":"monitor",
                      "WRIT_OPERATIONS_GENERATION":"head","WRIT_MANAGEMENT_AUDIT_SOURCE":"draft-owner",
                      "WRIT_APPROVAL_SERVICE_CONFIG":str(service_path),"WRIT_APPROVAL_SERVICE_DIGEST":service_digest}
            settings.update(WRIT_INTEGRATION_OWNER_SOCKET=str(installer_socket), WRIT_INTEGRATION_OWNER_UID=str(os.geteuid()))
            settings.update(WRIT_ADMIN_OWNER_SOCKET=str(channel), WRIT_ADMIN_OWNER_UID=str(os.geteuid()))
            if os.environ.get("WRIT_CONTRACT_PYTHON"):
                custom = sqlite3.connect(root/"custom-contracts")
                custom.executescript((sql/"contract_registry.sql").read_text())
                custom.executescript("PRAGMA application_id=0x57524331; PRAGMA user_version=1; "
                                     "INSERT INTO contract_owner VALUES(1,'tenant','project',NULL);")
                custom.close()
                settings["WRIT_CUSTOM_CONTRACT_DB"]=str(root/"custom-contracts")
            modules=DELIVERY/"m8"
            subprocess.run([sys.executable,"-I","-B","-c", """
import sys
sys.path.insert(0,sys.argv[1])
from hashlib import sha256
from durable_recall import SQLiteRecall
from recall_fixture import Consent, Memory, Provenance, Scope
scope=Scope("tenant","project")
source=Provenance("source","sha256:"+"a"*64,1)
consent=Consent(scope,"consent","subject","memory",1,source,sha256(b"ordinary").hexdigest(),1,4102444800)
SQLiteRecall.create(sys.argv[2],scope,"generation").reconcile(0,[Memory(consent,"ordinary",4102444800)])
""",str(modules),str(root/"recall")],check=True)
            settings.update(WRIT_RECALL_PYTHON=sys.executable, WRIT_RECALL_MODULES=str(modules),
                            WRIT_RECALL_DB=str(root/"recall"), WRIT_RECALL_TENANT="tenant",
                            WRIT_RECALL_PROJECT="project",WRIT_RECALL_GENERATION="generation",
                            WRIT_RECALL_MAX_STATE_BYTES="65536")
            with patch.dict(os.environ,settings), browser.server(config) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    tls=ssl.create_default_context(cafile=str(config.cert))
                    def request(method,path,body=None,**headers):
                        conn=http.client.HTTPSConnection("127.0.0.1",server.server_port,context=tls,timeout=5)
                        try:
                            conn.request(method,path,body=body,headers={"Cookie":browser.COOKIE+"="+cookie,**headers})
                            response=conn.getresponse()
                            return response.status,response.getheader("Set-Cookie",""),response.read()
                        finally:
                            conn.close()
                    code,flags,page=request("GET","/")
                    self.assertEqual(code,200)
                    self.assertIn("Secure; HttpOnly; SameSite=Strict",flags)
                    csrf=re.search(rb'name="csrf" value="([a-f0-9]+)"',page).group(1).decode()
                    headers={"Origin":"https://"+server.authority,"Content-Type":"application/json","X-Writ-CSRF":csrf}
                    body={"version":"/manage/v1","scope":{"tenant":"tenant","project":"project"},"operation":"identity.credential"}
                    route="/manage/v1/identity"
                    code,_,response=request("POST",route,json.dumps(body),**headers)
                    self.assertEqual(code,200,response)
                    self.assertEqual(json.loads(response)["result"]["subject"],"reader")
                    self.assertNotIn(token,response)
                    form_headers={"Origin":"https://"+server.authority,"Content-Type":"application/x-www-form-urlencoded"}
                    def submit(path,values):
                        return request("POST",path,urlencode({"csrf":csrf,**values}),**form_headers)
                    code,_,release=submit("/view/contracts",{})
                    self.assertEqual(code,200,release)
                    self.assertIn(b"principal-proof",release)
                    code,_,schema=submit("/view/schema",{"contract_id":"action-request"})
                    self.assertEqual(code,200,schema)
                    self.assertIn(b"properties",schema)
                    code,_,unknown=submit("/view/schema",{"contract_id":"unknown"})
                    self.assertEqual(code,400,unknown)
                    if os.environ.get("WRIT_CONTRACT_PYTHON"):
                        code,_,errors=submit("/view/example",{"contract_id":"action-request","contract_version":"1.0.0","example":"{}"})
                        self.assertEqual(code,200,errors)
                        self.assertIn(b"Validation failed",errors)
                        self.assertIn(b"pointer",errors)
                    candidate=(SOURCE/"m6/compiler/fixtures/permit.input.json").read_text().replace("m6-lab","tenant").replace("offline-proof","project")
                    fields={"id":"trial","expected_revision":"0","idempotency_key":"browser-create","candidate":candidate}
                    self.assertEqual(submit("/view/draft-create",fields)[0],400)
                    db.execute("INSERT INTO scoped_grants VALUES('reader','tenant','project','policy-author')")
                    db.commit()
                    code,_,preview=submit("/view/draft-create",fields)
                    self.assertEqual(code,200,preview)
                    def retained(name):
                        return html.unescape(re.search(rb'name="'+name.encode()+rb'" value="([^"]+)"',preview).group(1).decode())
                    apply={"review":retained("review"),"signature":retained("signature")}
                    self.assertEqual(submit("/apply/draft-create",apply|{"review":apply["review"].replace("trial","other")})[0],403)
                    self.assertEqual(submit("/apply/draft-clone",apply)[0],403)
                    db.execute("DELETE FROM scoped_grants WHERE role='policy-author'")
                    db.commit()
                    self.assertEqual(submit("/apply/draft-create",apply)[0],400)
                    db.execute("INSERT INTO scoped_grants VALUES('reader','tenant','project','policy-author')")
                    db.commit()
                    code,_,receipt=submit("/apply/draft-create",apply)
                    self.assertEqual(code,200,receipt)
                    self.assertEqual(submit("/apply/draft-create",apply)[2],receipt)
                    code,_,version=submit("/view/draft",{"id":"trial","revision":"1"})
                    self.assertEqual(code,200,version)
                    self.assertIn(b"Content digest",version)
                    link=html.unescape(re.search(rb'aria-current="page" href="([^"]+)"',version).group(1).decode())
                    self.assertEqual(request("GET",link)[2],version)
                    self.assertEqual(request("GET",link.replace("project=project","project=other"))[0],403)
                    self.assertEqual(request("GET",link.replace("id=trial","id=trial&id=foreign"))[0],403)
                    self.assertEqual(request("GET",link.replace("/view/draft?","/apply/draft-create?"))[0],403)
                    code,_,matches=submit("/view/global",{"query":"trial","limit":"10"})
                    self.assertEqual(code,200,matches)
                    self.assertIn(b"trial-host",matches)
                    self.assertIn(b"trial",matches)
                    self.assertNotIn(b"trial-private",matches)
                    self.assertNotIn(b"<h2>users</h2>",matches)
                    code,_,channel=submit("/view/approvals",{})
                    self.assertEqual(code,200,channel)
                    self.assertIn(b'href="http://localhost:8844/"',channel)
                    self.assertNotIn(b"writ_session",channel)
                    self.assertEqual(submit("/view/approvals",{"port":"8888"})[0],403)
                    check_cli_api_parity(self, request, headers, config, credential, body["scope"])
                    code, _, coverage_page = submit("/view/adapter-coverage", {"adapter":"tested-adapter"})
                    self.assertEqual(code,200,coverage_page)
                    self.assertIn(b"UNMEDIATED", coverage_page)
                    self.assertIn(b"UNVERIFIED", coverage_page)
                    self.assertEqual(submit("/view/adapter-coverage", {"adapter":"trial-host"})[0],400)
                    self.assertEqual(submit("/view/support-bundle", {})[0], 400)
                    db.execute("INSERT INTO knowledge_operators VALUES('reader','tenant','project')")
                    db.commit()
                    cmd = DELIVERY/"bin/writ" if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else config.management
                    def compare(family, operation, **fields):
                        envelope = json.dumps({"version":"/manage/v1","scope":body["scope"],"operation":operation, **fields})
                        direct = subprocess.run([cmd, family, config.management_db, credential], input=envelope, text=True,
                            capture_output=True, env=os.environ | {"WRIT_MANAGEMENT_IDENTITY_DB":str(config.identity_db)}, timeout=6)
                        code, _, payload = request("POST", "/manage/v1/"+family, envelope, **headers)
                        self.assertEqual(code,200,payload)
                        self.assertEqual(direct.returncode,0,direct.stdout)
                        self.assertEqual(json.loads(direct.stdout),json.loads(payload))
                        return json.loads(payload)["result"]
                    diagnostic = compare("operations","control.diagnostics")
                    self.assertTrue(all(set(row)=={"component","status"} for row in diagnostic["checks"]))
                    self.assertNotIn(attestation, json.dumps(diagnostic))
                    self.assertNotIn(fp, json.dumps(diagnostic))
                    self.assertNotIn(str(root), json.dumps(diagnostic))
                    service_path.write_text(json.dumps(service|{"approval":{"port":8888}}))
                    self.assertEqual(submit("/view/approvals",{})[0],400)
                    service_path.write_text(json.dumps(service))
                    observer.execute("DELETE FROM admitted_approval_channels")
                    observer.commit()
                    self.assertEqual(submit("/view/approvals",{})[0],400)
                    health=body|{"operation":"control.health"}
                    def components():
                        code,_,payload=request("POST","/manage/v1/operations",json.dumps(health),**headers)
                        self.assertEqual(code,200,payload)
                        return {r["component"]:r["status"] for r in json.loads(payload)["result"]["components"]}
                    states=components()
                    self.assertEqual(states["kernel"],"UNKNOWN")
                    self.assertEqual(states["broker"],"HEALTHY")
                    self.assertEqual(states["graph"],"UNKNOWN")
                    observer.execute("UPDATE component_health SET status='UNAVAILABLE' WHERE component='broker'")
                    observer.commit()
                    self.assertEqual(components()["broker"],"UNAVAILABLE")
                    search=body|{"operation":"control.search","query":"reader"}
                    self.assertEqual(submit("/view/audit-export", {"after":"0","through":"2","action_kind":"draft.create"})[0],400)
                    db.execute("INSERT INTO scoped_grants VALUES('reader','tenant','project','security-auditor')")
                    db.commit()
                    code,_,payload=request("POST","/manage/v1/search",json.dumps(search),**headers)
                    self.assertEqual(code,200,payload)
                    self.assertEqual(json.loads(payload)["result"]["groups"]["users"]["matches"],[{"subject":"reader"}])
                    compare("policy","create",id="second",expected_revision=0,idempotency_key="proof-range",
                            candidate=json.loads(candidate),preview=False)
                    first = compare("audit","audit.export", after=0, through=2, action_kind="draft.create")
                    self.assertEqual(len(first["archive"]["events"]),2)
                    valid = compare("audit","audit.verify", **first)
                    self.assertTrue(valid["verified"])
                    self.assertEqual(submit("/view/audit-export", {"after":"0","through":"2","action_kind":"draft.create"})[0],200)
                    def verify_offline(archive):
                        return subprocess.run([cmd,"verify-audit",first["commitment"]], input=json.dumps(archive),
                                              text=True,capture_output=True,timeout=4)
                    self.assertEqual(json.loads(verify_offline(first["archive"]).stdout), valid)
                    import copy
                    for change in ["modify", "remove", "order"]:
                        altered = copy.deepcopy(first["archive"])
                        if change == "modify":
                            altered["events"][0]["status"] = "modified"
                        elif change == "remove":
                            altered["events"].pop()
                        else:
                            altered["events"].reverse()
                        self.assertNotEqual(verify_offline(altered).returncode,0)
                    for overrides in [{"Origin":"https://foreign.example"},{"Host":"foreign.example"},
                                      {"X-Writ-CSRF":"incorrect"},{"Sec-Fetch-Site":"cross-site"}]:
                        self.assertEqual(request("POST",route,json.dumps(body),**(headers|overrides))[0],403)
                    self.assertEqual(request("GET","/",Host="foreign.example")[0],403)
                    self.assertEqual(request("POST",route,json.dumps(body|{"scope":{"tenant":"tenant","project":"other"}}),**headers)[0],403)
                    if os.environ.get("WRIT_CONTRACT_PYTHON"):
                        contract_target="tenant:tenant:custom"
                        contract={"contract_id":contract_target,"contract_version":"1.0.0","expected_revision":"0",
                                  "idempotency_key":"first-custom","schema":json.dumps({"$schema":"https://json-schema.org/draft/2020-12/schema",
                                        "type":"object","additionalProperties":False,"properties":{"value":{"type":"string"}}})}
                        code,_,preview=submit("/view/contract-draft",contract)
                        self.assertEqual(code,200,preview)
                        self.assertIn(b"schema_digest",preview)
                        with sqlite3.connect(root/"custom-contracts") as custom:
                            self.assertEqual(custom.execute("SELECT count(*) FROM contract_versions").fetchone(),(0,))
                        save={"review":retained("review"),"signature":retained("signature")}
                        code,_,receipt=submit("/apply/contract-draft",save)
                        self.assertEqual(code,200,receipt)
                        self.assertEqual(submit("/apply/contract-draft",save)[2],receipt)
                        code,_,details=submit("/view/schema",{"contract_id":contract_target})
                        self.assertEqual(code,200,details)
                        self.assertIn(b"Current dependency owner unavailable",details)
                        self.assertIn(b"Version history",details)
                        self.assertEqual(submit("/view/contract-draft",contract|{"contract_id":"action-request"})[0],400)
                    code,_,filtered=submit("/view/audit",{"principal_id":"reader","action_kind":"draft.create","status":"","limit":"3"})
                    self.assertEqual(code,200,filtered)
                    self.assertIn(b"principal_id",filtered)
                    db.execute("INSERT INTO memory_stewards VALUES('reader','tenant','project')")
                    db.commit()
                    memory_form={"memory_id":"memory","idempotency_key":"archive-once"}
                    code,_,preview=submit("/view/memory-archive",memory_form)
                    self.assertEqual(code,200,preview)
                    self.assertIn(b"Type archive memory",preview)
                    response={"review":retained("review"),"signature":retained("signature"),"confirmation":"archive other"}
                    self.assertEqual(submit("/apply/memory-archive",response)[0],400)
                    response["confirmation"]="archive memory"
                    code,_,saved=submit("/apply/memory-archive",response)
                    self.assertEqual(code,200,saved)
                    self.assertEqual(submit("/apply/memory-archive",response)[2],saved)
                    code,_,preview=submit("/view/memory-restore",memory_form|{"idempotency_key":"restore-once"})
                    self.assertEqual(code,200,preview)
                    restore={"review":retained("review"),"signature":retained("signature"),"confirmation":"restore memory"}
                    db.execute("DELETE FROM memory_stewards WHERE subject='reader'")
                    db.commit()
                    self.assertEqual(submit("/apply/memory-restore",restore)[0],400)
                    change = {"installation": "site", "display_name": "Reviewed project",
                              "expected_revision": "0", "idempotency_key": "browser-rename"}
                    self.assertEqual(submit("/view/project-rename", change)[0], 400)
                    db.execute("INSERT INTO installation_admins VALUES('site','tenant','project','reader')")
                    db.commit()
                    code, _, preview = submit("/view/project-rename", change)
                    self.assertEqual(code, 200, preview)
                    confirmation = {"review": retained("review"), "signature": retained("signature")}
                    db.execute("DELETE FROM installation_admins WHERE subject='reader'")
                    db.commit()
                    self.assertEqual(submit("/apply/project-rename", confirmation)[0], 400)
                    db.execute("INSERT INTO installation_admins VALUES('site','tenant','project','reader')")
                    db.commit()
                    code, _, applied = submit("/apply/project-rename", confirmation)
                    self.assertEqual(code, 200, applied)
                    self.assertIn(b"Reviewed project", applied)
                    self.assertEqual(submit("/apply/project-rename", confirmation)[2], applied)
                    self.assertEqual(request("GET", "/administration")[0], 200)
                    self.assertEqual(submit("/view/project-deletion-impact", {"installation":"site"})[0], 200)
                    setup = {"installation":"site", "name":"claude", "digest":selected, "expected_revision":"0",
                             "idempotency_key":"configure"}
                    self.assertEqual(submit("/view/integration-select", setup)[0], 400)
                    db.execute("INSERT INTO integration_admins VALUES('reader','tenant','project')")
                    db.commit()
                    code, _, preview = submit("/view/integration-select", setup)
                    self.assertEqual(code, 200, preview)
                    confirmation = {"review":retained("review"), "signature":retained("signature")}
                    self.assertFalse(target.exists())
                    code, _, reply = submit("/apply/integration-select", confirmation)
                    self.assertEqual(code, 200, reply)
                    self.assertEqual(target.read_bytes(), staged.read_bytes())
                    # An archived project can still be managed with an active scoped installation grant.
                    db.execute("UPDATE local_projects SET archived=1 WHERE project='project'")
                    db.commit()
                    self.assertEqual(request("GET","/")[0],403)
                    code, _, limited = request("GET", "/administration")
                    self.assertEqual(code, 200, limited)
                    self.assertIn(b"project-delete", limited)
                    self.assertNotIn(b"integration-select", limited)
                    self.assertEqual(submit("/apply/integration-select", confirmation)[0], 403)
                    db.execute("UPDATE local_projects SET archived=0 WHERE project='project'")
                    db.commit()
                    # A scoped disable issued independently also fences the installed browser.
                    db.execute("INSERT INTO local_project_accounts VALUES('tenant','project','reader',0)")
                    db.commit()
                    self.assertEqual(submit("/view/project-inspect", {"installation":"site"})[0], 400)
                    self.assertEqual(request("GET","/")[0], 403)
                    db.execute("DELETE FROM local_project_accounts WHERE subject='reader'")
                    db.commit()
                    issuer.execute("UPDATE browser_sessions SET revoked=1")
                    issuer.commit()
                    self.assertEqual(request("GET","/")[0],403)
                    issuer.execute("UPDATE browser_sessions SET revoked=0")
                    issuer.commit()
                    db.execute("UPDATE credentials SET revoked=1")
                    db.commit()
                    self.assertEqual(request("POST",route,json.dumps(body),**headers)[0],403)
                finally:
                    server.shutdown()
                    thread.join(5)
            observer.close()
            db.close()
            issuer.close()
if __name__ == "__main__":
    unittest.main()
