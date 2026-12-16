"""Exercise the shipped TLS management process with disposable session and scope owners."""
import hashlib
import html
import http.client
import importlib.util
import json
import os
from contextlib import closing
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
from unittest.mock import Mock, patch

SOURCE=Path(__file__).resolve().parents[1]
DELIVERY=Path(os.environ.get("WRIT_TEST_NATIVE_DELIVERY", SOURCE))
spec=importlib.util.spec_from_file_location("writ_browser",DELIVERY/"m9/browser_management.py")
browser=importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)

# The ten groups follow docs/control-center/management-api.md#essential-operations.
# A group is complete only when actual successful public CLI and TLS API calls matched.
ESSENTIAL = {
    "health": ["control.health"],
    "audit": ["audit.search","audit.timeline","audit.explain","audit.export","verify-audit"],
    "approvals": ["approval.channel","approval.list","approval.show","approval.approve","approval.deny","approval.revoke"],
    "policy": ["validate","simulate","publish","activate","deactivate","rollback","retire"],
    "contracts": ["contracts.browse","contracts.inspect","contracts.validate-example","contracts.create","contracts.publish","contracts.deprecate","contracts.retire"],
    "packs": ["packs.install","packs.verify","packs.inspect","packs.enable","packs.disable","packs.upgrade","packs.history","integration.coverage"],
    "knowledge": ["knowledge.import.start","knowledge.import.upload","knowledge.import.finish","knowledge.source.reindex","knowledge.reindex.run","knowledge.source.archive","knowledge.source.schedule_delete","knowledge.source.purge","knowledge.source.erasure_readback"],
    "memory": ["memory.inspect","memory.correct","memory.archive","memory.delete","memory.finalize_delete"],
    "administration": ["admin.project.create","admin.project.archive","admin.account.create","admin.account.disable","admin.role.grant","admin.role.revoke","keys.rotate","keys.revoke"],
    "recovery": ["backup","restore","migrate","control.diagnostics"],
}

def essential_report(observed, cli):
    # Merge only the matching binary's successful scoped owner exercises from the
    # fresh scratch directory selected by the test runner.
    if directory := os.environ.get("WRIT_TEST_PARITY_RESULTS"):
        with open(cli,"rb") as binary:
            digest=hashlib.file_digest(binary,"sha256").hexdigest()
        for family, operations in {
            "keys": ("keys.rotate","keys.revoke"),
            "memory": ("memory.correct","memory.finalize_delete"),
            "curate": ("knowledge.source.schedule_delete","knowledge.source.purge","knowledge.source.erasure_readback"),
        }.items():
            for operation in operations:
                receipt=Path(directory)/operation
                if receipt.exists():
                    result=json.loads(receipt.read_text())
                    if result != {"operation":operation,"family":family,"matched":True,"cli_sha256":digest}:
                        raise AssertionError("Invalid paired owner result for "+operation)
                    observed.add(operation)

    # Owner names describe missing positive evidence. Refusals never count as parity.
    owners = {
        "independent M4 ceremony": ESSENTIAL["approvals"][1:],
        "D-051 publication owner": ESSENTIAL["policy"][2:],
        "D-058 publication proof": ESSENTIAL["contracts"][-3:],
        "D-059 publisher and evaluator": ["packs.verify","packs.install","packs.enable","packs.disable","packs.upgrade"],
        "stopped installer and custodians": ["backup","restore","migrate"],
    }
    results = {}
    for group, operations in ESSENTIAL.items():
        results[group] = {op: "matched" if op in observed else next(
            (reason for reason, names in owners.items() if op in names), "unexercised in paired run"
        ) for op in operations}
    print(json.dumps({"essential_cli_api": results}, sort_keys=True))
    if os.environ.get("WRIT_REQUIRE_ESSENTIAL_PARITY") == "1":
        missing = {op for operations in ESSENTIAL.values() for op in operations if op not in observed}
        if missing:
            raise AssertionError("Missing positive paired operation evidence: " + ", ".join(sorted(missing)))

def check_cli_api_parity(case, request, headers, config, credential, scope, observed):
    """Compare actual CLI and HTTPS responses against the same current owners."""
    cli = DELIVERY / "bin/writ" if "WRIT_TEST_NATIVE_DELIVERY" in os.environ else config.management
    env = {**os.environ, "WRIT_MANAGEMENT_IDENTITY_DB": str(config.identity_db)}
    cases = [
        ("operations", "control.health", {}),
        ("audit", "audit.search", {"action_kind": "draft.create"}),
        ("approvals", "approval.channel", {}),
        ("packs", "packs.history", {"pack_id":"sample"}),
        ("packs", "packs.inspect", {"pack_id":"sample","pack_version":"1.0.0"}),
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
            observed.add(operation)


def check_browser_upload(case,request,headers,csrf,policy):
    boundary="WritBrowserMultipartBoundary"
    def multipart(route,params,files):
        chunks=[]
        for k,v in params.items():
            chunks.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode())
        for path,data in files:
            chunks.append((f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{path}"\r\n'
                           'Content-Type: application/octet-stream\r\n\r\n').encode()+data+b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        return request("POST",route,b"".join(chunks),**(headers|{"Content-Type":"multipart/form-data; boundary="+boundary}))
    def hidden(page,k):
        return html.unescape(re.search(rb'name="'+k.encode()+rb'" value="([^"]+)"',page).group(1).decode())
    form={"source":"uploaded-repository","version":"v1","refresh":"","attempt":"1","csrf":csrf}
    files=[("repo/docs/a.md",b"Browser-selected text\n"*900),("repo/b.txt","Scoped résumé".encode()),("repo/.git/config",b"skip")]
    code,_,review=multipart("/upload/repository",form,files)
    case.assertEqual(code,200,review)
    case.assertIn(b"2 supported files",review)
    case.assertIn(b"1 skipped",review)
    with sqlite3.connect(policy) as db:
        case.assertEqual(db.execute("SELECT count(*) FROM knowledge_import_jobs WHERE source='uploaded-repository'").fetchone(),(0,))
    approved={"csrf":csrf,"review":hidden(review,"review"),"signature":hidden(review,"signature")}
    case.assertEqual(multipart("/upload/confirm-repository",approved,[*files[:-2],("repo/b.txt",b"changed")])[0],400)
    code,_,receipt=multipart("/upload/confirm-repository",approved,files)
    case.assertEqual(code,200,receipt)
    case.assertIn(b"Staged import complete",receipt)
    case.assertIn(b"repo/docs/a.md",receipt)
    link=html.unescape(re.search(rb'href="(/view/import-job[^"]+)"',receipt).group(1).decode())
    code,_,status=request("GET",link)
    case.assertEqual(code,200,status)
    case.assertIn(b"indexed",status)
    case.assertEqual(multipart("/upload/confirm-repository",approved,files)[2],receipt)
    case.assertEqual(multipart("/upload/document",form,[("../outside.md",b"no")])[0],400)
    case.assertEqual(multipart("/upload/document",form,[("binary.exe",b"no")])[0],400)


def open_fixture_reader(identity, issuer, root, expires, scope):
    secret=secrets.token_bytes(48)
    fingerprint=browser.digest(secret)
    credential=root/fingerprint[7:]
    credential.write_bytes(secret)
    credential.chmod(0o600)
    cookie=secrets.token_hex(32)
    identity.execute("INSERT INTO credentials VALUES(?,'reader',0,?,0)",(fingerprint,expires))
    identity.execute("INSERT INTO scoped_grants VALUES('reader',?,?,'viewer')",scope)
    issuer.execute("INSERT INTO browser_sessions VALUES(?,'reader',?,?,?,0,?,0)",
                   (browser.digest(cookie.encode()),*scope,fingerprint,expires))
    identity.commit()
    issuer.commit()
    return cookie


def check_golden_explanation_pages(test, identity, issuer, replica, root, expires, request):
    original=json.loads((SOURCE/"docs/contracts/fixtures/decisions/m0-golden.json").read_bytes())
    cases=original["cases"]
    test.assertEqual(len({c["case_id"] for c in cases}),26)
    # These words distinguish the recorded missing conditions. The original
    # projection supplies every status, reason and rule; no rationale is fed to the UI.
    conditions={
        "DEFAULT_DENY":("no policy rule",), "UNKNOWN_CAPABILITY":("unknown capability",),
        "PRINCIPAL_UNVERIFIED":("principal proof","unverified"), "STATE_REVISION_CONFLICT":("state revisions","differ"),
        "POLICY_VERSION_MISMATCH":("policy digest","differs"), "POLICY_UNAVAILABLE":("policy bundle","unavailable"),
        "REQUEST_SCHEMA_INVALID":("schema validation",), "RESOURCE_NOT_CANONICAL":("canonical resource",),
        "RESOURCE_SCOPE_MISMATCH":("outside","scope"), "CAPABILITY_NOT_PERMITTED":("capability","permitting rule"),
        "DEADLINE_EXCEEDED":("deadline","passed"),
    }
    scopes={}
    with closing(sqlite3.connect(replica)) as audit, audit:
        for seq,c in enumerate(cases,1):
            base=original["base_request"] | c["patch"]
            scope=(base["tenant_id"],base["project_id"])
            if scope not in scopes:
                scopes[scope]=open_fixture_reader(identity,issuer,root,expires,scope)
            expected=c["expected"]
            audit.execute("""INSERT INTO audit_events(tenant,project,sequence,event_id,event_type,occurred_at,status,payload)
                          VALUES(?,?,?,?,'decision',?,?,?)""",
                          (*scope,seq,c["case_id"],original["now"],expected["status"],json.dumps(expected)))
    identity.commit()
    issuer.commit()
    for c in cases:
        with test.subTest(golden=c["case_id"]):
            base=original["base_request"] | c["patch"]
            scope=(base["tenant_id"],base["project_id"])
            path="/view/explain?"+urlencode({"tenant":scope[0],"project":scope[1],"event_id":c["case_id"]})
            code,_,page=request("GET",path,Cookie=browser.COOKIE+"="+scopes[scope])
            test.assertEqual(code,200,page)
            rendered=page.decode()
            test.assertIn("<h2>"+c["case_id"]+"</h2>",rendered)
            fields=dict((k,html.unescape(v)) for k,v in re.findall(r"<dt>([^<]+)</dt><dd>([^<]*)</dd>",rendered))
            expected=c["expected"]
            test.assertEqual(fields["Recorded status"],expected["status"])
            test.assertEqual(fields["reason code"],expected["reason_code"])
            test.assertEqual(json.loads(fields["matched rule ids"]),expected["matched_rule_ids"])
            if not expected["matched_rule_ids"] or expected["reason_code"]=="CAPABILITY_NOT_PERMITTED":
                for term in conditions[expected["reason_code"]]:
                    test.assertIn(term,fields["condition"].lower())


def check_transition_fixture_pages(test, replica, request, cookie):
    # Feed the frozen, reconciled AG outcomes through the scoped presentation
    # reader. Broker transaction and archive projection tests exercise the producers.
    fixture = SOURCE/"m1/fixtures/sets/transition-scenarios.jsonl"
    closure = json.loads((SOURCE/"m3/closure/exceptions.json").read_bytes())
    test.assertEqual(browser.digest(fixture.read_bytes()),closure["fixture_sha256"]["transition-scenarios"])
    differences = {row["case"]:row["actual"] for row in closure["exceptions"]
                   if row["set"] == "transition-scenarios" and row["kind"] == "difference"}
    checks = []
    sequence = 100
    with closing(sqlite3.connect(replica)) as audit, audit:
        for line in fixture.read_bytes().splitlines():
            case = json.loads(line)
            if not any(s["op"] == "promote" for s in case.get("input",{}).get("steps",[])):
                continue
            setup = case["input"]["initial"]
            revision = setup["revision"]
            scope = (setup["tenant_id"],setup["project_id"])
            committed = {}
            outcomes = differences.get(case["id"],case["expect"])["steps"]
            for step,outcome in zip(case["input"]["steps"],outcomes,strict=True):
                before = revision
                revision = outcome.get("revision",revision)
                if step["op"] != "promote" or outcome["result"] not in ("committed","refused"):
                    continue
                req = step["request"]
                attrs = req["action"]["attributes"]
                fingerprint = browser.digest(json.dumps(req,sort_keys=True,separators=(",",":")).encode())
                sequence += 1
                seq = sequence
                view = "transition"
                expected = {"Workflow":setup["workflow_id"]}
                if outcome["result"] == "committed":
                    if outcome.get("replayed"):
                        seq = committed[fingerprint]
                    else:
                        committed[fingerprint] = seq
                        audit.execute("INSERT INTO audit_workflow_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (*scope,seq,"1"*32,setup["workflow_id"],"promote",attrs["from_state"],attrs["to_state"],
                             revision,None,None,fingerprint,"2"*64))
                    expected.update({"Recorded state":attrs["to_state"],"Revision":str(revision)})
                else:
                    view = "transition-attempt"
                    if outcome["code"] == "WORKFLOW_UNKNOWN":
                        # The real broker cannot attribute an unknown workflow to this scope.
                        expected = None
                    else:
                        facts = dict(seq=seq,tenant_id=scope[0],project_id=scope[1],workflow_id=setup["workflow_id"],
                                     revision=before,from_state=attrs["from_state"],to_state=attrs["to_state"],
                                     request_id=req["request_id"],request_fingerprint=fingerprint,at=None,
                                     decision_status=None,decision_reason=None,grant_presented=False,record_id=None,
                                     outcome="refused",refusal_code=outcome["code"])
                        audit.execute("INSERT INTO audit_workflow_attempts VALUES(?,?,?,?,?,?)",
                                      (*scope,seq,"1"*32,json.dumps(facts),"2"*64))
                        expected.update({"Recorded attempt outcome":"refused","Broker refusal":outcome["code"],
                                         "Recorded authorization decision":"Unrecorded"})
                checks.append((case["id"],scope,view,seq,expected))
    for case,scope,view,seq,expected in checks:
        with test.subTest(transition=case,sequence=seq):
            path = "/view/"+view+"?"+urlencode({"tenant":scope[0],"project":scope[1],"sequence":seq})
            status,_,page = request("GET",path,Cookie=browser.COOKIE+"="+cookie)
            if expected is None:
                test.assertEqual(status,400,page)
                continue
            test.assertEqual(status,200,page)
            fields = dict((k,html.unescape(v)) for k,v in re.findall(r"<dt>([^<]+)</dt><dd>([^<]*)</dd>",page.decode()))
            for key,value in expected.items():
                test.assertEqual(fields[key],value)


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
            for attestor in ("stepup","archive"):
                with closing(sqlite3.connect(root/attestor)) as authority, authority:
                    authority.executescript((DELIVERY/"m9/administration_authority.sql").read_text())
                    authority.execute("INSERT INTO administration_authority VALUES(1,?,?,?,1)",(attestor,attestor,"local"))
            drill = root / "restore-drill.json"
            drill_report = {"contract":"writ-verified-local-recovery-drill/1","tenant":"tenant","project":"project",
                         "generation":3,"events":2,"through":5,"installation_identity_unrecorded":0,
                         **{k:hashlib.sha256(k.encode()).hexdigest() for k in ("sha256","profile_sha256","archive_sha256","stage_sha256")}}
            drill.write_text(json.dumps(drill_report))
            migration = root / "migration-preview.json"
            selector = root / "image-selection.json"
            selected_image = {"contract":"writ-offline-image/1","profile":"enterprise","target":"postgresql-17",
                              "generation":2,"previous":"1"*64,"package":"2"*64}
            plan = {"contract":"writ-migration-preview/1","scope":{"tenant":"tenant","project":"project"},
                    "selection":selected_image, "candidate":"3"*64,"rollback_image":selected_image["package"],
                    "statement_changes":[{"kind":"schema","action":"add","statement":"m10/postgres/security_owner_audit.sql"}],
                    "data_preview":None,"status":"Prepared for installer review"}
            migration.write_text(json.dumps(plan))
            selector.write_text(json.dumps(selected_image))
            channel = root / "admin.sock"
            process = subprocess.Popen([
                sys.executable, "-I", DELIVERY/"m9/installation_admin.py",
                "--identity-db", root/"identity", "--socket", channel,
                "--installation", "site", "--generation", "selected", "--client-uid", str(os.geteuid()),
                "--recovery-review","tenant","project",drill,browser.digest(drill.read_bytes())[7:],
                "--migration-review","tenant","project",migration,browser.digest(migration.read_bytes())[7:],selector,
                "--stepup",root/"stepup","stepup","local","--archive",root/"archive","archive","local",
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
            with closing(sqlite3.connect(root/"logging")) as logging, logging:
                logging.executescript((DELIVERY/"m9/management/src/installation_logging.sql").read_text())
                logging.execute("INSERT INTO logging_installation VALUES(1,'site','selected','tenant','project')")
            settings.update(WRIT_INSTALLATION_SETTINGS_DB=str(root/"logging"),
                            WRIT_INSTALLATION_ID="site", WRIT_INSTALLATION_SETTINGS_GENERATION="selected")
            settings.update(WRIT_INTEGRATION_OWNER_SOCKET=str(installer_socket), WRIT_INTEGRATION_OWNER_UID=str(os.geteuid()))
            settings.update(WRIT_ADMIN_OWNER_SOCKET=str(channel), WRIT_ADMIN_OWNER_UID=str(os.geteuid()))
            stages = root / "knowledge-stages"
            stages.mkdir(mode=0o700)
            with closing(sqlite3.connect(root/"knowledge-policy")) as policy, policy:
                for name in ("knowledge_policy", "source_metadata", "imports", "source_health", "source_lifecycle", "source_deletion", "source_purge"):
                    policy.executescript((DELIVERY/"m9/management/src"/(name+".sql")).read_text())
            db.execute("INSERT INTO knowledge_curators VALUES('reader','tenant','project')")
            db.commit()
            settings.update(WRIT_KNOWLEDGE_STAGES=str(stages), WRIT_KNOWLEDGE_POLICY=str(root/"knowledge-policy"))
            # Only recorded state is seeded here. These bytes supply no publisher or evaluator authority.
            registry_id = secrets.token_hex(16)
            with closing(sqlite3.connect(root/"packs")) as packs, packs:
                packs.executescript((sql/"contract_registry.sql").read_text())
                packs.executescript((sql/"pack_registry.sql").read_text())
                packs.executescript("PRAGMA application_id=0x57524331; PRAGMA user_version=2; "
                                   "INSERT INTO contract_owner VALUES(1,'tenant','project',0);")
                packs.execute("INSERT INTO pack_owner VALUES(1,?,?)",(registry_id,secrets.token_hex(16)))
                manifest = json.loads((SOURCE/"docs/packs/examples/review-audit.json").read_text())
                manifest.update(pack_id="sample", version="1.0.0", signature_ref="publisher", evaluators=[],
                    supported_modes=["external_host"],tool_capabilities=["fs.read"], task_types=["review"],
                    workflows=[{"workflow_id":"review","task_type":"review","steps":["review","record"],"human_gates":[]}],
                    artifacts=[{"artifact_type":"report","schema_ref":"tenant:tenant:report@1.0.0"}],
                    memory={"read_types":[],"write_types":[],"retention_class":"ephemeral"},
                    limits={"max_tool_calls":1,"max_duration_seconds":60,"max_model_calls":0})
                envelope = json.dumps({"signature":"0"*128, "payload":{"purpose":"writ-capability-pack-signature/1",
                    "scope":{"tenant":"tenant","project":"project"},"compatibility":"2.0","key_id":"publisher",
                    "manifest":manifest, "contracts":[{"id":"tenant:tenant:report","version":"1.0.0",
                    "digest":browser.digest(b"sample schema")}],"rubrics":[]}}, separators=(",",":"),sort_keys=True)
                envelope_digest = browser.digest(envelope.encode())
                entry = json.dumps({"operation":"install","pack_id":"sample","envelope_digest":envelope_digest})
                packs.execute("INSERT INTO pack_audit VALUES (1,'sample','1.0.0','install','reader',?,?,?,NULL,?,?,?)",
                              ("key","request","intent","ceremony",entry,browser.digest(entry.encode())))
                packs.execute("INSERT INTO pack_versions VALUES('sample','1.0.0',?,?,1)",(envelope,envelope_digest))
            settings.update(WRIT_PACK_REGISTRY_DB=str(root/"packs"), WRIT_PACK_REGISTRY_ID=registry_id)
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
                            payload = response.read()
                            if response.getheader("Content-Type", "").startswith("text/html") and path != "/management-help.html":
                                self.assertIn(b"/management-help.html", payload)
                                if hasattr(self, "observe_page"):
                                    self.observe_page(method, path.partition("?")[0], response.status, payload)
                            return response.status,response.getheader("Set-Cookie",""),payload
                        finally:
                            conn.close()
                    code,flags,page=request("GET","/")
                    self.assertEqual(code,200)
                    self.assertIn("Secure; HttpOnly; SameSite=Strict",flags)
                    csrf=re.search(rb'name="csrf" value="([a-f0-9]+)"',page).group(1).decode()
                    headers={"Origin":"https://"+server.authority,"Content-Type":"application/json","X-Writ-CSRF":csrf}
                    check_browser_upload(self,request,headers,csrf,root/"knowledge-policy")
                    body={"version":"/manage/v1","scope":{"tenant":"tenant","project":"project"},"operation":"identity.credential"}
                    route="/manage/v1/identity"
                    code,_,response=request("POST",route,json.dumps(body),**headers)
                    self.assertEqual(code,200,response)
                    self.assertEqual(json.loads(response)["result"]["subject"],"reader")
                    self.assertNotIn(token,response)
                    with patch.object(server, "telemetry", Mock()) as spans:
                        self.assertEqual(request("POST", route, json.dumps(body),
                                                 **(headers | {"X-Writ-CSRF": "invalid"}))[0], 403)
                        spans.record.assert_not_called()
                        self.assertEqual(request("POST", route, json.dumps(body), **headers)[0], 200)
                        event = spans.record.call_args.args
                        self.assertEqual(event[:3], ("identity", "identity.credential", body["scope"]))
                        self.assertTrue(event[-1])
                    form_headers={"Origin":"https://"+server.authority,"Content-Type":"application/x-www-form-urlencoded"}
                    def submit(path,values):
                        return request("POST",path,urlencode({"csrf":csrf,**values}),**form_headers)
                    def screens(cases):
                        for name, values in cases.items():
                            with self.subTest(screen=name):
                                status, _, rendered = submit("/view/" + name, values)
                                self.assertEqual(status, 200, rendered)
                                self.assertIn(b"Help for this screen", rendered)

                    families = {definition[0] for definition in browser.FORMS.values()}
                    self.assertEqual(families - browser.presentation.TOPICS.keys(), set())
                    print(f"Contextual help topics cover {len(browser.FORMS)} of {len(browser.FORMS)} management task forms.")
                    self.assertIn(b"Help for this screen",page)
                    self.assertIn(b'aria-label="Management areas"',page)
                    self.assertIn(b'href="#section-knowledge-memory"',page)
                    self.assertIn(b'id="area-curate"',page)
                    self.assertIn(b"Use Advanced view",page)
                    self.assertEqual(request("POST","/appearance",urlencode({"csrf":"invalid","mode":"advanced"}),**form_headers)[0],403)
                    mode_status,mode_cookie,_=submit("/appearance",{"mode":"advanced"})
                    self.assertEqual(mode_status,200)
                    self.assertIn("HttpOnly",mode_cookie)
                    display_cookie=mode_cookie.split(";",1)[0]
                    scope_cookie=browser.COOKIE+"="+cookie+"; "+display_cookie
                    self.assertIn(b"Use Basic view",request("GET","/",Cookie=scope_cookie)[2])
                    form=urlencode({"csrf":csrf})
                    self.assertIn(b"<details open><summary>Advanced record details",request("POST","/view/contracts",form,Cookie=scope_cookie,**form_headers)[2])
                    self.assertEqual(request("GET","/",Cookie=display_cookie)[0],403)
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
                    receipt_href = html.unescape(re.search(rb'<a href="([^"]+)">View the recorded change',receipt)[1].decode())
                    self.assertEqual(request("GET",receipt_href)[0], 200)
                    corpus = json.dumps([{"kind":"synthetic.inspect","resource":"synthetic:tenant/project/inventory/report"}])
                    screens({"draft-edit": {**fields,"candidate":candidate.replace("report","report2"),"expected_revision":"1","idempotency_key":"next-edit"},
                             "draft-clone": {"id":"cloned","expected_revision":"0","idempotency_key":"next-clone","source_id":"trial","source_revision":"1"},
                             "simulate": {"id":"trial","revision":"1","corpus":corpus},
                             "compare": {"id":"trial","revision":"1","source_id":"trial","source_revision":"1","corpus":corpus}})
                    code,_,version=submit("/view/draft",{"id":"trial","revision":"1"})
                    self.assertEqual(code,200,version)
                    self.assertIn(b"Content digest",version)
                    link=html.unescape(re.search(rb'aria-current="page" href="([^"]+)"',version).group(1).decode())
                    self.assertEqual(request("GET",link)[2],version)
                    denied = request("GET",link.replace("project=project","project=other"))
                    self.assertEqual(denied[0],403)
                    self.assertIn(b"Access help",denied[2])
                    self.assertEqual(denied[2], request("GET","/view/unknown?tenant=x&project=y")[2])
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
                    observed = set()
                    check_cli_api_parity(self, request, headers, config, credential, body["scope"], observed)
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
                        started = int(time.time())
                        direct = subprocess.run([cmd, family, config.management_db, credential], input=envelope, text=True,
                            capture_output=True, env=os.environ | {"WRIT_MANAGEMENT_IDENTITY_DB":str(config.identity_db)}, timeout=6)
                        between = int(time.time())
                        code, _, payload = request("POST", "/manage/v1/"+family, envelope, **headers)
                        finished = int(time.time())
                        self.assertEqual(code,200,payload)
                        self.assertEqual(direct.returncode,0,direct.stdout)
                        local, remote = json.loads(direct.stdout), json.loads(payload)
                        if operation == "memory.inspect":
                            for report in (local,remote):
                                timestamp=report["result"].pop("observed_at")
                                self.assertLessEqual(started,timestamp)
                                self.assertLessEqual(timestamp,int(time.time()))
                        if operation == "memory.delete" and fields.get("preview") is True:
                            grace = 7 * 86400
                            for report, earliest, latest in ((local, started, between), (remote, between, finished)):
                                deadline = report["result"].pop("delete_after")
                                self.assertLessEqual(earliest + grace, deadline)
                                self.assertLessEqual(deadline, latest + grace)
                        self.assertEqual(local,remote)
                        if fields.get("preview") is not True:
                            observed.add(operation)
                        return json.loads(payload)["result"]
                    pack_state = compare("packs","packs.inspect",pack_id="sample",pack_version="1.0.0")
                    self.assertEqual(pack_state["envelope"],json.loads(envelope))
                    self.assertEqual(submit("/view/pack-history", {"pack_id":"sample"})[0], 200)
                    with patch.dict(os.environ, {"WRIT_PACK_REGISTRY_ID":secrets.token_hex(16)}):
                        self.assertEqual(submit("/view/pack-history", {"pack_id":"sample"})[0], 400)
                    started = compare("curate","knowledge.import.start",source="cancel-source",source_version="first",
                        kind="document",expected_files=1,expected_bytes=2,expected_revision=0,
                        idempotency_key="cancel-start",preview=False)["job"]
                    target_job = started["job"]
                    code, _, preview = submit("/view/import-cancel", {"job":target_job, "expected_revision":"1",
                                                                     "idempotency_key":"cancel-browser"})
                    self.assertEqual(code, 200, preview)
                    cancel = {"review":retained("review"), "signature":retained("signature")}
                    self.assertEqual(submit("/apply/import-cancel", cancel | {"typed_confirmation":"wrong"})[0],403)
                    code, _, receipt = submit("/apply/import-cancel", cancel | {"typed_confirmation":target_job})
                    self.assertEqual(code, 200, receipt)
                    self.assertIn(b"cancel", receipt)
                    begin = compare("curate","knowledge.import.start",source="comparison",source_version="first",
                        kind="repository",expected_files=2,expected_bytes=4,expected_revision=0,
                        idempotency_key="compare-start",preview=False)["job"]
                    job = begin["job"]
                    compare("curate","knowledge.import.upload",job=job,idempotency_key="compare-upload",
                        expected_revision=1,preview=False,path="file.txt",file_bytes=2,offset=0,
                        file_digest=browser.digest(b"ok"),text="ok")
                    compare("curate","knowledge.import.upload",job=job,idempotency_key="compare-second",
                        expected_revision=2,preview=False,path="other.txt",file_bytes=2,offset=0,
                        file_digest=browser.digest(b"no"),text="no")
                    finish = compare("curate","knowledge.import.finish",job=job,idempotency_key="compare-finish",
                        expected_revision=3,preview=False)
                    compare("curate","knowledge.import.status",job=job)
                    self.assertIn("job",finish)
                    # Publish the actual staged checkpoint in the disposable policy owner.
                    stage = finish["job"]["result"]
                    policy_pin = browser.digest(b"selected comparison policy")
                    source_ref = stage["source_ref"]
                    with closing(sqlite3.connect(root/"knowledge-policy")) as policy, policy:
                        policy.execute("INSERT INTO knowledge_publications VALUES('tenant','project',?,?,?,?)",
                            (policy_pin,int(stage["checkpoint_revision"]),stage["checkpoint_digest"],int(stage["generation"])))
                        policy.execute("INSERT INTO knowledge_sources VALUES('tenant','project',?,?,?)",
                            (source_ref,stage["observed_at"],stage["observed_at"]))
                    with patch.dict(os.environ,{"WRIT_KNOWLEDGE_CATALOG":str(stages/stage["slot"])}):
                        screens({"import-job": {"job": job}, "browse": {"limit": "10"},
                                 "search": {"query": "ok"}, "retrieval": {"query": "ok", "limit": "10"},
                                 "source": {"source_ref": source_ref}, "health": {},
                                 "provenance": {"digest": browser.digest(b"ok"), "limit": "1"},
                                 "metadata": {"source": source_ref}})
                        screens({"metadata-edit": {"source":source_ref,"policy_digest":policy_pin,"expected_revision":"0",
                                                   "title":"Comparison","tags":"[]","authority_level":"reference",
                                                   "owner":"reader","idempotency_key":"metadata-review"}})
                        dispute = {"left_digest":browser.digest(b"ok"),"right_digest":browser.digest(b"no"),
                                   "reason":"The two source records disagree.","expected_revision":"0","idempotency_key":"conflict"}
                        screens({"conflict-open": dispute})
                        compare("curate","knowledge.conflict.open",**(dispute | {"expected_revision":0}),preview=False)
                        screens({"conflict-resolve": dispute | {"expected_revision":"1","idempotency_key":"resolved"}})
                        refresh = compare("curate","knowledge.refresh.start",source="comparison",source_version="second",
                                          predecessor_ref=source_ref,kind="repository",expected_files=1,expected_bytes=2,
                                          expected_revision=0,idempotency_key="refresh",preview=False)["job"]["job"]
                        screens({"refresh-job": {"job":refresh}, "refresh-cancel": {"job":refresh,"expected_revision":"1",
                                                                                     "idempotency_key":"cancel-refresh"}})
                        target_source = {"source_ref":source_ref,"policy_digest":policy_pin,"preview":False}
                        for revision, action in enumerate(("archive","restore")):
                            op = "knowledge.source."+action
                            fields = target_source | {"expected_revision":revision,"idempotency_key":"source-"+action}
                            screens({"source-"+action: {k: str(v) for k,v in fields.items() if k != "preview"}})
                            previewed = compare("curate",op,**(fields | {"preview":True}))
                            compare("curate",op,**fields,confirmation=previewed["confirmation"])
                        screens({"source-reindex": {"source_ref":source_ref, "policy_digest":policy_pin,
                                                    "expected_revision":"2", "idempotency_key":"source-queue"}})
                        queued=compare("curate","knowledge.source.reindex",**target_source,expected_revision=2,
                            idempotency_key="source-queue")
                        screens({"reindex-status": {"job":queued["job"]},
                                 "reindex-run": {"job":queued["job"], "expected_revision":"1", "idempotency_key":"source-run"},
                                 "reindex-cancel": {"job":queued["job"], "expected_revision":"1", "idempotency_key":"queue-cancel"}})
                        compare("curate","knowledge.reindex.run",job=queued["job"],expected_revision=1,
                            idempotency_key="source-run",preview=False)
                        compare("curate","knowledge.reindex.status",job=queued["job"])
                    # Release the test publication so the independent multipart exercise uses its own first stage.
                    with closing(sqlite3.connect(root/"knowledge-policy")) as policy, policy:
                        policy.execute("DELETE FROM knowledge_sources WHERE source_ref=?",(source_ref,))
                        policy.execute("DELETE FROM knowledge_publications")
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
                    self.assertIn(b"<dt>Broker</dt><dd>UNAVAILABLE",request("GET","/")[2])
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
                    code, _, verified = submit("/view/audit-verify", {"commitment":first["commitment"],
                                                                      "archive":json.dumps(first["archive"])})
                    self.assertEqual(code,200,verified)
                    self.assertIn(b"verified",verified)
                    self.assertNotIn(b'aria-current="page" href="/view/audit-verify?',verified)
                    self.assertEqual(submit("/view/audit-export", {"after":"0","through":"2","action_kind":"draft.create"})[0],200)
                    def verify_offline(archive):
                        return subprocess.run([cmd,"verify-audit",first["commitment"]], input=json.dumps(archive),
                                              text=True,capture_output=True,timeout=4)
                    self.assertEqual(json.loads(verify_offline(first["archive"]).stdout), valid)
                    observed.add("verify-audit")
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
                        screens({"validate-schema": {"schema":json.dumps({"$schema":"https://json-schema.org/draft/2020-12/schema","type":"string"})}})
                        compare("contracts","contracts.validate-example",contract_id="action-request",contract_version="1.0.0",example={})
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
                        receipt_href = html.unescape(re.search(rb'<a href="([^"]+)">View the recorded change',receipt)[1].decode())
                        self.assertEqual(request("GET",receipt_href)[0], 200)
                        recovered=json.loads(save["review"])["body"]
                        compare("contracts","contracts.create",**{k:v for k,v in recovered.items() if k not in ("scope","version","operation")})
                        review_fields = {"contract_id":contract_target,"contract_version":"1.0.0",
                                         "expected_revision":"1","change":"publish"}
                        self.assertEqual(submit("/view/contract-review",review_fields)[0],400)
                        # Review under a distinct scoped human. No signing authority is installed.
                        review_token = secrets.token_bytes(48)
                        review_fp = browser.digest(review_token)
                        review_credential = root/review_fp[7:]
                        review_credential.touch(mode=0o600)
                        review_credential.write_bytes(review_token)
                        review_cookie = secrets.token_hex(32)
                        with db:
                            db.execute("INSERT INTO principals VALUES('reviewer','management',1)")
                            db.execute("INSERT INTO scoped_grants VALUES('reviewer','tenant','project','publisher')")
                            db.execute("INSERT INTO credentials VALUES(?,'reviewer',0,?,0)",(review_fp,expires))
                        with issuer:
                            issuer.execute("INSERT INTO browser_sessions VALUES(?,'reviewer','tenant','project',?,0,?,0)",
                                           (browser.digest(review_cookie.encode()),review_fp,expires))
                        review_path = "/view/contract-review?" + urlencode(body["scope"] | review_fields)
                        code, _, reviewed = request("GET",review_path,Cookie=browser.COOKIE+"="+review_cookie)
                        self.assertEqual(code,200,reviewed)
                        code,_,details=submit("/view/schema",{"contract_id":contract_target})
                        self.assertEqual(code,200,details)
                        self.assertIn(b"Current dependency owner unavailable",details)
                        self.assertIn(b"Version history",details)
                        self.assertEqual(submit("/view/contract-draft",contract|{"contract_id":"action-request"})[0],400)
                    screens({"components": {}, "metrics": {"window": "1h"}, "warnings": {},
                             "support-bundle": {}, "account": {}, "roles": {}, "validate": {"id": "trial", "revision": "1"},
                             "draft-history": {"id": "trial", "limit": "10"},
                             "pack-inspect": {"pack_id": "sample", "pack_version": "1.0.0"},
                             "memory": {"memory_id": "memory"}, "memory-list": {"limit": "10"}})
                    # A replica timeline carries decision/effect correlation absent from draft-only events.
                    replica = root/"decision-replica"
                    with closing(sqlite3.connect(replica)) as audit, audit:
                        audit.executescript((sql/"audit_replica.sql").read_text())
                        audit.executescript((sql/"audit_workflow.sql").read_text())
                        audit.execute("INSERT INTO audit_workflow_source VALUES(1,?)",("1"*32,))
                        for seq,project,workflow in [(3,"project","local-review"),(4,"other","foreign-review")]:
                            audit.execute("INSERT INTO audit_workflow_events VALUES('tenant',?,?,?,?,?,?,?,?,?,?,?,?)",
                                (project,seq,"1"*32,workflow,"promote","verifying","accepted",2,"receipt","record",
                                 browser.digest(b"review request"),"2"*64))
                        for sequence, kind, outcome in [(1,"decision","allow"),(2,"effect.receipt","observed_success")]:
                            audit.execute("INSERT INTO audit_events VALUES('tenant','project',?,?,?,'2026-01-01T12:00:00Z','trace','request','reader','run',?,NULL,?)",
                                         (sequence,"event-"+str(sequence),kind,outcome,json.dumps({"reason_code":"WORKSPACE_FILE_PERMITTED"} if kind=="decision" else {})))
                    with patch.dict(os.environ,{"WRIT_MANAGEMENT_AUDIT_DB":str(replica)}):
                        del os.environ["WRIT_MANAGEMENT_AUDIT_SOURCE"]
                        transition = compare("audit","audit.transition",sequence=3)
                        self.assertEqual(transition["consumed_record"],"record")
                        code,_,transition_page=submit("/view/transition",{"sequence":"3"})
                        self.assertEqual(code,200,transition_page)
                        self.assertIn(b"local-review",transition_page)
                        self.assertIn(b"A subsequent effect has its own decision and grant history",transition_page)
                        self.assertNotIn(b"Required approval grant consumed",transition_page)
                        self.assertEqual(submit("/view/transition",{"sequence":"4"})[2],submit("/view/transition",{"sequence":"5"})[2])
                        capture = json.loads((SOURCE/"m6/management/fixtures/recorded-transitions.json").read_bytes())
                        record = capture["records"][0]
                        for obj in (record["request"],record["acceptance_record"],record["current_state"]):
                            obj.update(tenant_id="tenant",project_id="project")
                        record["request"]["action"]["resource"]["canonical_resource_id"]="workflow:tenant/project/workflow"
                        claim = record["acceptance_record"]
                        claim["criteria"].append({**claim["criteria"][0],"criterion_id":"advice","mandatory":False,
                                                  "required_class":"model_assisted","evaluator_trust":"MA","evaluator_id":"reviewer-model"})
                        def canonical_digest(obj):
                            return browser.digest(json.dumps(obj,sort_keys=True,separators=(",",":")).encode())
                        claim["record_digest"] = canonical_digest({k:v for k,v in claim.items() if k!="record_digest"})
                        # The record can be presented by a different request; only the original
                        # complete request fingerprint selects this captured evaluation.
                        other_capture = json.loads(json.dumps(record))
                        other_capture["id"] = "different-attempt"
                        other_capture["request"]["request_id"] = "other-attempt"
                        capture["records"].append(other_capture)
                        capture_path = root/"transitions.json"
                        capture_path.write_text(json.dumps(capture))
                        with sqlite3.connect(replica) as audit:
                            audit.execute("INSERT INTO audit_workflow_events VALUES('tenant','project',6,?,'workflow','promote','verifying','accepted',1,'captured-receipt',?,?,?)",
                                ("1"*32,claim["acceptance_record_id"],canonical_digest(record["request"]),"2"*64))
                        with patch.dict(os.environ,{"WRIT_MANAGEMENT_TRANSITIONS":str(capture_path)}):
                            with sqlite3.connect(replica) as audit:
                                decision = {"grant_sha256":"sha256:"+"1"*64, "authorization_policy":"sha256:"+"4"*64,
                                            "criteria":[{"criterion":"review","evaluation":"evaluation-h","evaluator":"reviewer",
                                                         "reported_mandatory":True,"reported_result":"pass","trust":"H",
                                                         "attestation":None,"signoff":"signoff-result","resolved_evidence":[]},
                                                        {"criterion":"build","evaluation":"evaluation-m","evaluator":"runner",
                                                         "reported_mandatory":True,"reported_result":"pass","trust":"M",
                                                         "attestation":"runner-attestation","signoff":None,"resolved_evidence":[]}]}
                                audit.execute("INSERT INTO audit_workflow_proofs VALUES('tenant','project',6,?,?,?,?)",
                                    (json.dumps(["runner-attestation"]),json.dumps([{"criterion":"review","signoff":"signoff-result"}]),"3"*64,json.dumps(decision)))
                            enriched = compare("audit","audit.transition",sequence=6)
                            self.assertEqual(enriched["consumed_evidence"]["human_signoffs"],[{"criterion":"review","signoff":"signoff-result"}])
                            self.assertEqual(enriched["acceptance_record_claims"]["criteria"],claim["criteria"])
                            code,_,detail=submit("/view/transition",{"sequence":"6"})
                            self.assertEqual(code,200,detail)
                            self.assertIn(b"Human signoff for review",detail)
                            self.assertIn(b"Required approval grant consumed",detail)
                            self.assertIn(b"Consumed runner attestation",detail)
                            self.assertIn(b"Claimed evaluator trust",detail)
                            self.assertIn(b"model_assisted",detail)
                            # A refusal can reference the same presented record. The trusted
                            # decision and refusal are distinct from its evaluator claims.
                            attrs = record["request"]["action"]["attributes"]
                            facts = dict(seq=7,tenant_id="tenant",project_id="project",workflow_id="workflow",
                                         revision=0,from_state=attrs["from_state"],to_state=attrs["to_state"],
                                         request_id=record["request"]["request_id"],request_fingerprint=canonical_digest(record["request"]),
                                         at=None,decision_status="allow",decision_reason="TRANSITION_PERMITTED",
                                         grant_presented=False,record_id=claim["acceptance_record_id"],
                                         outcome="refused",refusal_code="ACCEPTANCE_EXPIRED")
                            with sqlite3.connect(replica) as audit:
                                for proj,seq in (("project",7),("other",8)):
                                    audit.execute("INSERT INTO audit_workflow_attempts VALUES('tenant',?,?,?,?,?)",
                                                  (proj,seq,"1"*32,json.dumps(facts|{"seq":seq,"project_id":proj}),"2"*64))
                            attempt = compare("audit","audit.transition_attempt",sequence=7)
                            self.assertEqual(attempt["acceptance_record_claims"]["criteria"],claim["criteria"])
                            code,_,blocked=submit("/view/transition-attempt",{"sequence":"7"})
                            self.assertEqual(code,200,blocked)
                            for detail_text in (b"ACCEPTANCE_EXPIRED",b"TRANSITION_PERMITTED",b"Claimed evaluator trust",b"model_assisted"):
                                self.assertIn(detail_text,blocked)
                            self.assertNotIn(b"Evidence consumed with this promotion",blocked)
                            self.assertEqual(submit("/view/transition-attempt",{"sequence":"8"})[2],
                                             submit("/view/transition-attempt",{"sequence":"9"})[2])
                            record["request"]["request_id"]="changed"
                            capture_path.write_text(json.dumps(capture))
                            self.assertEqual(submit("/view/transition",{"sequence":"6"})[0],400)
                            self.assertEqual(submit("/view/transition-attempt",{"sequence":"7"})[0],400)
                        timeline = compare("audit","audit.timeline",trace_id="trace")
                        self.assertEqual(len(timeline["events"]),2)
                        screens({"timeline": {"trace_id": "trace"}})
                        compare("audit","audit.explain",event_id="event-1")
                        check_golden_explanation_pages(self,db,issuer,replica,root,expires,request)
                        transition_cookie = open_fixture_reader(db,issuer,root,expires,("t1","p1"))
                        check_transition_fixture_pages(self,replica,request,transition_cookie)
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
                    def compare_review(family, review, **extra):
                        selected = json.loads(review)["body"]
                        for name in ("scope", "version"):
                            selected.pop(name)
                        return compare(family, **(selected | extra))
                    compare_review("memory",response["review"],confirmation="archive memory")
                    compare("memory","memory.inspect",memory_id="memory")
                    code,_,preview=submit("/view/memory-restore",memory_form|{"idempotency_key":"restore-once"})
                    self.assertEqual(code,200,preview)
                    restore={"review":retained("review"),"signature":retained("signature"),"confirmation":"restore memory"}
                    db.execute("DELETE FROM memory_stewards WHERE subject='reader'")
                    db.commit()
                    self.assertEqual(submit("/apply/memory-restore",restore)[0],400)
                    db.execute("INSERT INTO memory_stewards VALUES('reader','tenant','project')")
                    db.commit()
                    compare_review("memory",restore["review"],confirmation="restore memory")
                    code, _, delete_page = submit("/view/memory-delete", {"memory_id":"memory","idempotency_key":"delete-once"})
                    self.assertEqual(code,200,delete_page)
                    self.assertIn(b'action="/apply/memory-delete"', delete_page)
                    deletion=compare("memory","memory.delete",preview=True,memory_id="memory")
                    compare("memory","memory.delete",preview=False,memory_id="memory",idempotency_key="delete-once",
                        confirmation="delete memory",**{k:deletion[k] for k in ("expected_revision","head_revision","evidence_sha256")})
                    code, _, undo_page = submit("/view/memory-undo", {"memory_id":"memory","idempotency_key":"undo-memory"})
                    self.assertEqual(code,200,undo_page)
                    self.assertIn(b'action="/apply/memory-undo"', undo_page)
                    change = {"installation": "site", "display_name": "Reviewed project",
                              "expected_revision": "0", "idempotency_key": "browser-rename"}
                    self.assertEqual(submit("/view/migration-preview",{"installation":"site"})[0],400)
                    self.assertEqual(submit("/view/project-rename", change)[0], 400)
                    self.assertEqual(submit("/view/restore-drill",{"installation":"site"})[0],400)
                    # Existing installation binding, credential and browser session are owned independently.
                    bootstrap = {"installation":"site","generation":"selected","scope":body["scope"]}
                    def commission(mode, payload):
                        return json.loads(subprocess.check_output(
                            [config.management,"bootstrap-admin",root/"identity",credential,mode],
                            input=json.dumps(payload).encode(), timeout=5))["result"]
                    proposed = commission("--preview", bootstrap)
                    self.assertEqual(proposed["plan"]["subject"],"reader")
                    commissioned = commission("--apply", bootstrap | {"confirmation":proposed["confirmation"]})
                    self.assertIsInstance(commissioned["grant_audit_sequence"],int)
                    code, _, first_overview = request("GET","/")
                    self.assertEqual(code,200)
                    self.assertIn(b"Overview",first_overview)
                    self.assertEqual(request("GET","/administration")[0],200)
                    self.assertEqual(compare("administration","admin.recovery.inspect",installation="site")["records"], drill_report)
                    code, _, receipt_page = submit("/view/restore-drill",{"installation":"site"})
                    self.assertEqual(code,200,receipt_page)
                    self.assertIn(b"grant audit continuity",receipt_page)
                    drill.write_bytes(drill.read_bytes()+b" ")
                    self.assertEqual(submit("/view/restore-drill",{"installation":"site"})[0],400)

                    posture = compare("operations", "control.posture", installation="site")
                    self.assertIsNone(posture["selected_profile"])
                    self.assertIsNone(posture["open_risk_acceptances"])
                    posture_path = root / "posture.json"
                    posture_path.write_text(json.dumps({
                        "contract":"writ-security-posture-observation/1", "tenant":"tenant", "project":"project",
                        "installation":"site", "observed_at":sample_time, "valid_until":expires,
                        "selected_profile":"hook-integrated/advisory", "unverified_items":["adapter-coverage"],
                        "key_expiry":[{"key_id":"permit/primary","expires":"2027-01-02T00:00:00Z"}],
                        "open_risk_acceptances":["D-014"]
                    }))
                    subprocess.run([sys.executable,"-I",DELIVERY/"m9/collect_operations.py",
                        "--observer",root/"observations","--owner","monitor","--generation","head",
                        "--tenant","tenant","--project","project","posture","--installation","site",
                        "--source",posture_path,"--source-digest",browser.digest(posture_path.read_bytes())],
                        check=True,stdout=subprocess.PIPE)
                    posture = compare("operations", "control.posture", installation="site")
                    self.assertEqual(posture["open_risk_acceptances"], ["D-014"])
                    code, _, posture_page = submit("/view/posture",{"installation":"site"})
                    self.assertEqual(code,200,posture_page)
                    for text in (b"hook-integrated/advisory", b"adapter-coverage", b"permit/primary", b"2027-01-02", b"D-014"):
                        self.assertIn(text,posture_page)
                    self.assertEqual(submit("/view/posture",{"installation":"foreign"})[0],400)
                    response = compare("administration","admin.migration.inspect",installation="site")
                    self.assertEqual(response["records"],plan)
                    code, _, rendered = submit("/view/migration-preview",{"installation":"site"})
                    self.assertEqual(code,200,rendered)
                    self.assertIn(b"Verified rollback image",rendered)
                    self.assertIn(b"security_owner_audit.sql",rendered)
                    selector.write_text(json.dumps(selected_image | {"generation":3}))
                    self.assertEqual(submit("/view/migration-preview",{"installation":"site"})[0],400)
                    selector.write_text(json.dumps(selected_image))
                    original = migration.read_bytes()
                    migration.write_bytes(original+b" ")
                    self.assertEqual(submit("/view/migration-preview",{"installation":"site"})[0],400)
                    migration.write_bytes(original)
                    code, _, preview = submit("/view/project-rename", change)
                    self.assertEqual(code, 200, preview)
                    confirmation = {"review": retained("review"), "signature": retained("signature")}
                    db.execute("DELETE FROM installation_admins WHERE subject='reader'")
                    db.commit()
                    self.assertEqual(submit("/view/posture",{"installation":"site"})[0],400)
                    self.assertEqual(submit("/apply/project-rename", confirmation)[0], 400)
                    db.execute("INSERT INTO installation_admins VALUES('site','tenant','project','reader')")
                    db.commit()
                    code, _, applied = submit("/apply/project-rename", confirmation)
                    self.assertEqual(code, 200, applied)
                    self.assertIn(b"Reviewed project", applied)
                    history_link = html.unescape(re.search(rb'<a href="([^"]+)">View the recorded change',applied)[1].decode())
                    self.assertEqual(request("GET",history_link)[0],200)
                    self.assertEqual(submit("/apply/project-rename", confirmation)[2], applied)
                    compare_review("administration",confirmation["review"])
                    compare("administration","admin.project.inspect",installation="site")
                    def change_admin(action, revision, **fields):
                        op="admin."+action
                        options={"installation":"site","expected_revision":revision,"idempotency_key":"parity-"+body["scope"]["project"]+"-"+str(revision),**fields}
                        screens({action.replace(".", "-"): {k: str(v) for k,v in options.items()}})
                        plan=compare("administration",op,preview=True,**options)
                        for attestor in plan["required_evidence"]:
                            now=int(time.time())
                            with closing(sqlite3.connect(root/attestor)) as authority, authority:
                                authority.execute("INSERT INTO administration_evidence VALUES(?,1,?,?,?,0)",
                                    (plan["preview_digest"],secrets.token_hex(8),now-1,now+250))
                        return compare("administration",op,preview=False,confirmation=plan["preview_digest"],**options)
                    change_admin("account.create",1,subject="second-reader")
                    change_admin("role.grant",2,subject="second-reader",role="viewer")
                    change_admin("role.revoke",3,subject="second-reader",role="viewer")
                    change_admin("account.disable",4,subject="second-reader")
                    screens({"account-enable":{"installation":"site","subject":"second-reader","expected_revision":"5",
                                               "idempotency_key":"enable-account"}})
                    screens({"logging": {"component":"settings","installation":"site"},
                             "logging-change": {"installation":"site","component":"settings","level":"info","sink":"local-journal",
                                                "idempotency_key":"settings","expected_revision":"0"},
                             "project-inspect": {"installation": "site"},
                             "account-inspect": {"installation": "site", "subject": "second-reader"},
                             "admin-history": {"installation": "site"}})
                    # A separate, scope-selected browser lease can create a new preassigned administrative scope.
                    issuer.execute("UPDATE browser_sessions SET project='new-project'")
                    issuer.commit()
                    db.execute("INSERT INTO installation_admins VALUES('site','tenant','new-project','reader')")
                    db.commit()
                    body["scope"]["project"]="new-project"
                    try:
                        self.assertEqual(submit("/view/migration-preview",{"installation":"site"})[0],400)
                        change_admin("project.create",0,display_name="New project")
                        screens({"account-add":{"installation":"site","subject":"second-reader","expected_revision":"1",
                                                "idempotency_key":"add-account"}})
                        change_admin("project.archive",1)
                    finally:
                        body["scope"]["project"]="project"
                        issuer.execute("UPDATE browser_sessions SET project='project'")
                        issuer.commit()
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
                    screens({"integration-inspect": {"installation":"site","name":"claude"}})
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
                    essential_report(observed, cmd)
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
