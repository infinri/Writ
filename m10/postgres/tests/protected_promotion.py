"""Exercise an admitted broker with signed, disposable ordinary M3/M6 evidence."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import tempfile

import promotion_grant

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT.parents[1]
EXAMPLES = ROOT / "docs/contracts/proposed/examples"
T, P = "promotion-test", "project"
SCOPE = f"'{T}','{P}',repeat('a',64),repeat('b',64),1"


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sign(obj, byte):
    del obj["auth"]["mac"]
    obj["auth"]["mac"] = hmac.new(bytes([byte]) * 32, canonical(obj), hashlib.sha256).hexdigest()


def literal(value):
    return "'" + value.replace("'", "''") + "'"


def query(sql):
    result = subprocess.run(["psql", "-XAtwq", "-v", "ON_ERROR_STOP=1", "-c", sql],
                            stdout=subprocess.PIPE, text=True, check=True)
    return result.stdout.strip()


def fixture(directory):
    entry = json.loads((EXAMPLES / "evaluator-registry-entry.valid.json").read_text())
    record = json.loads((EXAMPLES / "authenticated-acceptance-record.valid.json").read_text())
    attestation = json.loads((EXAMPLES / "runner-attestation.valid.json").read_text())
    bundle = json.loads((ROOT / "m1/fixtures/transition/m1-transition.bundle.json").read_text()
                        .replace("fixture-tenant", T).replace("fixture-project", P))
    bundle["trusted_principal_issuers"].append("writ-host-adapter:delegated")
    # This fixture starts at verifying and tests the protected accepted destination.
    bundle["workflow_protection"]["protected_transitions"] = []
    for statement in bundle["statements"]:
        if statement["statement_id"] == "permit-start-verification":
            statement["from_states"].append("accepted")
        if statement["statement_id"] == "approve-deploy":
            statement["to_states"].append("staged")
    authorization = digest(canonical({k: v for k, v in bundle.items() if k != "publisher_signature"}))
    artifact = digest(b"immutable fixture")
    command = digest(canonical({"contract": "writ-command/1", "command_id": "cargo-test",
                                "program_digest": digest(b"fixture"), "args": [], "env": []}))
    entry.update(scope={"tenant_id": T, "project_id": P}, registry_revision=1, published_at="2026-11-07T11:00:00Z")
    entry["command"]["command_digest"] = command
    r = record["record"]
    r.update(tenant_id=T, project_id=P, state_revision=0, artifact_digest=artifact, criteria=r["criteria"][:1])
    del r["record_digest"]
    r["record_digest"] = digest(canonical(r))
    record["evaluations"] = record["evaluations"][:1]
    record["evaluations"][0].update(registry_revision=1, evidence_digests=[digest(b"resolved")])
    sign(record, 19)
    attestation.update(tenant_id=T, project_id=P, state_revision=0, artifact_digest=artifact, input_digests=[artifact],
                       canonical_target=f"workflow:{T}/{P}/wf-1", command_digest=command, registry_revision=1)
    sign(attestation, 23)
    request = {"contract_version": "2.0", "tenant_id": T, "project_id": P, "request_id": "promote",
               "trace_id": "trace-1", "principal": {"id": "agent:session-1", "verified_by": "writ-host-adapter:fixture",
               "authn_method": "os_peer_credential", "roles": ["agent"]}, "session_id": "session-1", "agent_id": None,
               "parent_session_id": None, "idempotency_key": "promote", "expected_state_revision": 0,
               "policy_bundle_sha": None, "deadline_at": None,
               "action": {"kind": "workflow.transition", "resource": {"uri": "writ-workflow://wf-1",
               "canonical_resource_id": f"workflow:{T}/{P}/wf-1"}, "action_digest": artifact, "requested_capabilities": [],
               "attributes": {"from_state": "verifying", "to_state": "accepted", "acceptance_record_id": "acc-1",
                              "artifact_snapshot_id": "snap-1", "artifact_digest": artifact}}}
    effect = dict(request, request_id="effect", expected_state_revision=1, idempotency_key="worker-effect",
                  action={"kind": "file.write", "requested_capabilities": [], "action_digest": artifact,
                          "resource": {"uri": "file:///one", "canonical_resource_id": f"workspace:{T}/{P}/one"},
                          "attributes": {"workflow_id": "wf-1", "artifact_snapshot_id": "snap-1", "artifact_digest": artifact,
                                         "promotion_receipt_id": "promotion:wf-1:1"}})
    values = {"effect": effect,"record": record, "attestation": attestation, "entry": entry, "request": request, "bundle": bundle}
    requirements = {key: r[key] for key in ("acceptance_policy_id", "acceptance_policy_version", "acceptance_policy_bundle_sha")}
    requirements["criteria"] = [{"criterion_id": "build", "required_class": "mechanical"}]
    reopen = dict(request, request_id="reopen", idempotency_key="reopen", expected_state_revision=1,
                  action=dict(request["action"], attributes={"from_state":"accepted","to_state":"verifying"}))
    values["reopen"] = reopen
    values["requirements"] = requirements
    (directory / "input.json").write_bytes(canonical(values))
    query(f"""
        INSERT INTO writ_migration.writer_admission VALUES ({SCOPE},1);
        INSERT INTO writ_ledger.scope_role VALUES ('{T}','{P}','fixture_worker'),('{T}','{P}','fixture_takeover'),('{T}','{P}','fixture_observer');
        INSERT INTO writ_ledger.promotion_broker VALUES ('{T}','{P}','fixture_worker');
        INSERT INTO writ_ledger.evaluator_publisher VALUES ('{T}','{P}','fixture_takeover');
        INSERT INTO writ_ledger.authorization_revision VALUES ('{T}','{P}',1,{literal(authorization)},1,'fixture_takeover');
        INSERT INTO writ_ledger.workflow_protection VALUES ('{T}','{P}',1,ARRAY['accepted','deployed'],'[]');
        INSERT INTO writ_ledger.workflow_revision VALUES ('{T}','{P}','wf-1',0,'task-1','verifying','snap-1','{artifact}',
            1,'alice','fixture','test','source','2026-11-07T10:00:00Z',1,'fixture_takeover');
        INSERT INTO writ_ledger.acceptance_policy_revision VALUES ('{T}','{P}',1,{literal(canonical(requirements).decode())},
            '{{"file.write":["accepted","verifying"]}}','2026-11-07T10:00:00Z','alice','fixture','test','source',1,'fixture_takeover');
        INSERT INTO writ_ledger.tenant_quota VALUES ('{T}',4,0);
        INSERT INTO writ_ledger.takeover_sink VALUES ('{T}','{P}','promotion-sink','fixture_observer');
    """)
    for purpose, label, byte in (("ingress", "promotion", 17), ("acceptance-record", "acc-key-1", 19),
                                 ("runner-attestation", "runner-key-1", 23), ("ingress", "withdrawn", 27)):
        material = digest(b"writ-key-material/1\0" + bytes([byte]) * 32)
        query(f"INSERT INTO writ_ledger.key_registry(key_id,purpose,material_digest) VALUES ('{purpose}/{label}','{purpose}','{material}')")
    query(f"""INSERT INTO writ_ledger.key_revocation(tenant,project,epoch,recorded_by,scope,key_id,purpose,material_digest,revoked_at,actor,reason)
        SELECT '{T}','{P}',1,'fixture_takeover','key_id',key_id,purpose,material_digest,'2026-11-07T11:00:00Z','{{"endpoint":"admin.sock","os_principal":"uid:0","pid":1,"principal_kind":"os","verified_by":"so_peercred"}}','test withdrawal'
        FROM writ_ledger.key_registry WHERE key_id='ingress/withdrawn'""")

    promotion_grant.prepare(directory, values, query, canonical, digest, sign)


def ordinary_refusals(reopen):
    bundle = query(f"SELECT bundle_sha FROM writ_ledger.authorization_revision WHERE tenant='{T}'")
    material = digest(b"writ-key-material/1\0" + bytes([17]) * 32)
    scoped = f"tenant='{T}' AND project='{P}'"
    def outcome(to_state, setup="", revision=2, label="ingress/promotion", key_material=material):
        request = dict(reopen, idempotency_key="refused-edge", expected_state_revision=revision,
                       action=dict(reopen["action"], attributes={"from_state":"verifying","to_state":to_state}))
        raw = canonical(request)
        audit = {"tenant":T,"project":P,"workflow":"wf-1","record":None,"criteria":[],
                 "fingerprint":digest(raw),"authorization_policy":bundle,"grant_sha256":None}
        return query(f"""BEGIN; {setup} SET SESSION AUTHORIZATION fixture_worker;
            SELECT outcome FROM writ_ledger.commit_ordinary_transition({SCOPE},{literal(label)},
                {literal(key_material)},{literal(raw.decode())},{literal(bundle)},{literal(canonical(audit).decode())},
                '2026-11-07T11:00:00Z',NULL,NULL); ROLLBACK""")
    assert outcome("accepted") == "policy"
    edges = literal(canonical([{"from_state":"verifying","to_state":"planning"}]).decode())
    assert outcome("planning", f"UPDATE writ_ledger.workflow_protection SET protected_edges={edges} WHERE {scoped};") == "policy"
    assert outcome("planning", f"DELETE FROM writ_ledger.workflow_protection WHERE {scoped};") == "policy"
    assert outcome("planning", revision=1) == "revision"
    assert outcome("planning", label="ingress/withdrawn", key_material=digest(b"writ-key-material/1\0" + bytes([27])*32)) == "seal"
    assert query(f"SELECT count(*) FROM writ_ledger.promotion_receipt WHERE {scoped} AND idempotency_key='refused-edge'") == "0"


def downstream():
    def action(phase, receipt, key):
        attrs = {"workflow_id": "wf-1", "artifact_snapshot_id": "snap-1", "artifact_digest": digest(b"immutable fixture"),
                 "promotion_receipt_id": receipt}
        body = canonical({"tenant_id": T, "project_id": P, "idempotency_key": key, "expected_state_revision": 2,
                          "action": {"kind": "file.write", "attributes": attrs, "resource": {"canonical_resource_id": "file:one"}}})
        material = digest(b"writ-key-material/1\0" + bytes([17]) * 32)
        bundle = query(f"SELECT bundle_sha FROM writ_ledger.authorization_revision WHERE tenant='{T}'")
        return query(f"SET SESSION AUTHORIZATION fixture_worker; SELECT outcome FROM writ_ledger.{phase}_sealed_allow("
                     f"{SCOPE},'ingress/promotion','{material}','{key}',{literal(body.decode())},'{bundle}',2)")
    # An incomplete restore must not produce a reusable promotion binding,
    # even when the visible workflow and receipt rows both survived.
    assert query(f"""BEGIN;
        DELETE FROM writ_ledger.promotion_attestation WHERE record_id='acc-1';
        SET SESSION AUTHORIZATION fixture_worker;
        SELECT promoted_revision IS NULL FROM writ_ledger.read_promoted_workflow({SCOPE},'wf-1');
        ROLLBACK""") == "t"
    # Losing the ordinary audit/receipt must refuse even if the last protected
    # record and its attestations survived. Roll each simulated loss back.
    for missing in (
        "DELETE FROM writ_ledger.enterprise_audit_anchor WHERE kind='ordinary_transition' AND tenant='promotion-test'",
        "DELETE FROM writ_ledger.promotion_receipt WHERE tenant='promotion-test' AND idempotency_key='reopen'",
    ):
        assert query(f"""BEGIN; {missing};
            SET SESSION AUTHORIZATION fixture_worker;
            DO $$ BEGIN
                PERFORM FROM writ_ledger.read_promoted_workflow({SCOPE},'wf-1');
                RAISE EXCEPTION 'accepted damaged ordinary state';
            EXCEPTION WHEN raise_exception THEN
                IF SQLERRM <> 'ordinary transition history missing' THEN RAISE; END IF;
            END $$;
            SELECT true; ROLLBACK""") == "t"
    assert action("reserve", "promotion:wf-1:2", "ordinary-is-no-proof") == "authority"
    assert action("reserve", "promotion:wf-1:0", "wrong") == "authority"
    assert action("reserve", "promotion:wf-1:1", "valid") == "reserved"
    assert action("dispatch", "promotion:wf-1:1", "valid") == "dispatched"
    assert action("reserve", "promotion:wf-1:1", "stale") == "reserved"
    query(f"INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,workflow,3,task,state,'next',digest,authorization_revision,"
          f"operator_id,issuer,'artifact-update','fixture-source',issued_at,epoch,recorded_by FROM writ_ledger.workflow_revision WHERE tenant='{T}' AND workflow='wf-1' AND revision=2")
    assert action("dispatch", "promotion:wf-1:1", "stale") == "revision"


def quorum_case(directory):
    values = json.loads((directory / "input.json").read_text().replace("wf-1", "wf-quorum")
                        .replace("acc-1", "acc-quorum").replace("att-1", "vote-one"))
    envelope = values["record"]
    record = envelope["record"]
    del record["record_digest"]
    record["record_digest"] = digest(canonical(record))
    envelope.update(contract_version="authenticated-acceptance-record/3", attempt_id="attempt-quorum",
                    contributions=[{"criterion_id":"build", "evaluator_id":name, "attestation_id":vote}
                                   for name, vote in (("ci-runner","vote-one"), ("ci-two","vote-two"))])
    envelope["evaluations"][0]["signoff_id"] = None
    sign(envelope, 19)
    for slot, name, vote, revision, key, byte in (
        ("attestation","ci-runner","vote-one",1,"runner-key-1",23),
        ("second","ci-two","vote-two",2,"runner-key-2",29),
    ):
        att = json.loads(json.dumps(values["attestation"]))
        att.update(contract_version="runner-attestation/2", attempt_id="attempt-quorum", verdict="pass",
                   attestation_id=vote, evaluator_id=name, registry_revision=revision,
                   evidence_digests=[digest(b"resolved")])
        att["auth"]["key_id"] = key
        sign(att, byte)
        values[slot] = att
    entry = values["entry"]
    entry.update(evaluator_id="ci-two", registry_revision=2)
    entry["attestation"]["key_id"] = "runner-key-2"
    values["request"].update(idempotency_key="quorum", request_id="quorum")
    path = directory / "quorum.json"
    path.write_bytes(canonical(values))
    material = digest(b"writ-key-material/1\0" + bytes([29])*32)
    policy = record["acceptance_policy_bundle_sha"]
    query(f"""INSERT INTO writ_ledger.quorum_selection VALUES ('{T}','{P}','{policy}','build',
            '{{"ci-runner":"group-one","ci-two":"group-two"}}');
        INSERT INTO writ_ledger.key_registry(key_id,purpose,material_digest)
            VALUES ('runner-attestation/runner-key-2','runner-attestation','{material}');
        INSERT INTO writ_ledger.workflow_revision
            SELECT tenant,project,'wf-quorum',revision,task,state,snapshot,digest,authorization_revision,
                operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by
            FROM writ_ledger.workflow_revision WHERE tenant='{T}' AND workflow='wf-1' AND revision=0""")
    return path


def delegated_case(directory, env):
    base=json.loads((directory / "input.json").read_bytes())
    raw=base["reopen"]
    raw.update(session_id="child", agent_id="child-agent", parent_session_id="root",
               expected_state_revision=0, request_id="delegated", idempotency_key="delegated")
    raw["action"]["resource"]["canonical_resource_id"]=f"workflow:{T}/{P}/wf-delegated"
    raw["action"]["resource"]["uri"]="writ-workflow://wf-delegated"
    raw["principal"]["verified_by"]="writ-host-adapter:delegated"
    realm=raw["principal"]["verified_by"]
    binding={"ledger":"fixture-ledger","issuer":"session-issuer","realm":realm,"tenant":T,"project":P,"generation":1}
    empty=digest(canonical({"contract":"writ-session-history/1","binding":binding}))
    sessions=[{"id":"root","generation":1},{"id":"child","generation":1}]
    members=[{"session":sessions[0],"agent":"root-agent","principal":"alice","parent":None},
             {"session":sessions[1],"agent":"child-agent","principal":raw["principal"]["id"],"parent":sessions[0]}]
    chain=digest(canonical({"contract":"writ-delegation-chain/2","tenant":T,"project":P,"members":members}))
    env_doc={"contract":"writ-delegated-action/2","authority":binding,"members":members,"session":sessions[1],
             "principal":{"verified_by":realm},"action_request":raw}
    events=[{"operation":"open","revision":i+1,"member":m} for i,m in enumerate(members)]
    events.append({"operation":"close","revision":3,"member":sessions[0]})
    heads=[]
    history=empty
    for event in events:
        history=digest(canonical({"contract":"writ-session-event/1","binding":binding,"previous":history,"event":event}))
        heads.append({"contract":"writ-session-head/1","binding":binding,"principal":{"verified_by":"session-issuer"},
                      "revision":event["revision"],"history":history})
    base["session_case"]={"empty":empty,"envelope":env_doc,"events":events,"heads":heads,
        "attestation":{"contract":"writ-delegated-request/1","binding":binding,"principal":{"verified_by":"session-issuer"},
                       "request":digest(canonical(env_doc)),"chain":chain}}
    # The same service-bound presenter submits a separate protected transition.
    record=base["record"]["record"]
    record.update(workflow_id="wf-delegated",state_revision=1,acceptance_record_id="acc-delegated")
    del record["record_digest"]
    record["record_digest"]=digest(canonical(record))
    base["record"]["evaluations"][0]["attestation_id"]="att-delegated"
    sign(base["record"],19)
    att=base["attestation"]
    att.update(workflow_id="wf-delegated",state_revision=1,acceptance_record_id="acc-delegated",
               canonical_target=f"workflow:{T}/{P}/wf-delegated",attestation_id="att-delegated")
    sign(att,23)
    protected=json.loads(json.dumps(base["request"]))
    protected.update(session_id="child",agent_id="child-agent",parent_session_id="root",expected_state_revision=1,
                     request_id="delegated-protected",idempotency_key="delegated-protected")
    protected["principal"]["verified_by"]=realm
    protected["action"]["resource"]=raw["action"]["resource"]
    protected["action"]["attributes"]["acceptance_record_id"]="acc-delegated"
    protected_env=dict(env_doc,action_request=protected)
    base["session_case"]["protected"]=protected_env
    base["session_case"]["protected_attestation"]=dict(base["session_case"]["attestation"],request=digest(canonical(protected_env)))
    grant_raw=json.loads(json.dumps(raw))
    grant_raw.update(request_id="delegated-grant",idempotency_key="delegated-grant",expected_state_revision=2)
    grant_raw["action"]["attributes"]={"from_state":"accepted","to_state":"staged"}
    grant_env=dict(env_doc,action_request=grant_raw)
    base["session_case"]["grant"]=grant_env
    base["session_case"]["grant_attestation"]=dict(base["session_case"]["attestation"],request=digest(canonical(grant_env)))
    path=directory/"session.json"
    path.write_bytes(canonical(base))
    query(f"""INSERT INTO writ_ledger.m4_human VALUES ('{T}','{P}','writ-local','linked-reviewer',
            '2026-11-01T00:00:00Z','writ-local','admin',ARRAY['writ-host-adapter:delegated'],ARRAY['root-agent'],false);
        INSERT INTO writ_ledger.m4_passkey VALUES ('{T}','{P}','writ-local','linked-reviewer','linked-key','fixture',false);
        INSERT INTO writ_ledger.m4_approver_role(tenant,project,issuer,subject,assignment,granted_at)
            VALUES ('{T}','{P}','writ-local','linked-reviewer','linked-role','2026-11-01T00:00:00Z');
        INSERT INTO writ_ledger.key_registry(key_id,purpose,material_digest)
        VALUES ('ingress/lifecycle','ingress','{digest(b"writ-key-material/1"+bytes([0])+bytes([31])*32)}'),
               ('ingress/session-host','ingress','{digest(b"writ-key-material/1"+bytes([0])+bytes([33])*32)}');
        INSERT INTO writ_ledger.session_authority VALUES ('{T}','{P}',{literal(canonical(binding).decode())},'fixture_takeover',
            'ingress/lifecycle','ingress/session-host',0,'{empty}');
        INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,'wf-delegated',0,task,'accepted',snapshot,digest,
            authorization_revision,operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by FROM writ_ledger.workflow_revision
            WHERE tenant='{T}' AND workflow='wf-1' AND revision=0""")
    subprocess.run(["cargo","test","--locked","--manifest-path",str(PROJECT/"Cargo.toml"),"--test",
                    "protected_promotion_live","--","--ignored","--nocapture"],check=True,env=dict(env,WRIT_PROMOTION_INPUT=str(path)))
    audit=json.loads(query(f"SELECT audit FROM writ_ledger.promotion_receipt WHERE tenant='{T}' AND idempotency_key='delegated'"))
    assert query(f"SELECT count(*) FROM writ_ledger.m4_grant_use u JOIN writ_ledger.promotion_receipt r ON (u.tenant,u.project,u.promotion_key)=(r.tenant,r.project,r.idempotency_key) WHERE r.idempotency_key='delegated-grant' AND r.audit ? 'delegation' AND u.is_promotion") == "1"
    assert audit["fingerprint"]==digest(canonical(env_doc)) and audit["delegation"]["history"]==heads[1]["history"]
    assert query(f"SELECT count(*) FROM writ_ledger.session_event WHERE tenant='{T}'")=="3"
    # Probe the use-time checks against the committed evidence. The owner temporarily
    # disables the immutable-enrollment trigger solely to simulate corruption.
    check=f"""SELECT result.outcome FROM writ_ledger.promotion_receipt r
        JOIN writ_ledger.m4_grant_use u ON (u.tenant,u.project,u.promotion_key)=(r.tenant,r.project,r.idempotency_key)
        JOIN writ_ledger.m4_challenge c ON u.grant_label='approval/'||c.request_id AND c.status='consumed'
        CROSS JOIN LATERAL writ_ledger.check_session_transition_grant(r.tenant,r.project,u.grant_label,
            {literal(canonical(grant_raw).decode())}::jsonb,r.fingerprint,r.audit->>'authorization_policy',c.binding,
            c.decided_at,r.audit->'delegation') result
        WHERE r.idempotency_key='delegated-grant'"""
    assert query(check)=="valid"
    assert query(f"""BEGIN; ALTER TABLE writ_ledger.m4_human DISABLE TRIGGER m4_human_history;
        UPDATE writ_ledger.m4_human SET linked_subjects=ARRAY['ROOT-AGENT'],
        linked_issuers=ARRAY['different-realm'] WHERE subject='promo-reviewer'; {check}; ROLLBACK""")=="mismatch"
    assert query(f"""BEGIN; UPDATE writ_ledger.time_floor SET floor_s=floor_s-1
        WHERE tenant='{T}' AND project='{P}'; {check}; ROLLBACK""")=="authority"
    earlier=check.replace("c.decided_at,r.audit", "'2026-11-07T10:59:59Z',r.audit")
    assert query(earlier)=="authority"


def main():
    with tempfile.TemporaryDirectory() as temp:
        fixture(Path(temp))
        env = dict(os.environ, WRIT_PROMOTION_INPUT=str(Path(temp) / "input.json"))
        subprocess.run(["cargo", "test", "--locked", "--manifest-path", str(PROJECT / "Cargo.toml"), "--test",
                        "protected_promotion_live", "--", "--ignored", "--nocapture"], check=True, env=env)
        assert query(f"SELECT count(*) FROM writ_ledger.promotion_receipt WHERE tenant='{T}'") == "4"
        assert query("SELECT count(*) FROM writ_ledger.promotion_attestation WHERE record_id='acc-1'") == "1"
        assert query(f"SELECT count(writ_ledger.read_enterprise_fact(audit_seq)) FROM writ_ledger.enterprise_audit_anchor "
                     f"WHERE tenant='{T}' AND kind IN ('protected_promotion','evaluator_publication')") == "3"
        promotion_grant.verify(query, SCOPE, literal)
        ordinary_refusals(json.loads((Path(temp) / "input.json").read_bytes())["reopen"])
        assert query(f"SELECT count(writ_ledger.read_enterprise_fact(audit_seq)) FROM writ_ledger.enterprise_audit_anchor "
                     f"WHERE tenant='{T}' AND kind='ordinary_transition'") == "2"
        assert query(f"SELECT count(*) FROM writ_ledger.m4_grant_use u JOIN writ_ledger.promotion_receipt r "
                     f"ON (u.tenant,u.project,u.promotion_key)=(r.tenant,r.project,r.idempotency_key) "
                     f"WHERE u.tenant='{T}' AND u.idempotency_key='ordinary-grant' AND r.record_id IS NULL "
                     f"AND r.audit->>'grant_sha256'='sha256:'||encode(sha256(convert_to(u.grant_label,'UTF8')),'hex')") == "1"
        downstream()
        delegated_case(Path(temp),env)
        path = quorum_case(Path(temp))
        def run_quorum(**settings):
            subprocess.run(["cargo", "test", "--locked", "--manifest-path", str(PROJECT / "Cargo.toml"),
                            "--test", "protected_promotion_live", "--", "--ignored", "--nocapture"], check=True,
                           env=dict(env, WRIT_PROMOTION_INPUT=str(path), **settings))
        scoped = f"tenant='{T}' AND project='{P}' AND criterion='build'"
        query(f"UPDATE writ_ledger.quorum_selection SET eligible=jsonb_set(eligible,'{{ci-two}}','\"group-one\"') WHERE {scoped}")
        run_quorum(WRIT_QUORUM_PUBLISH="1", WRIT_QUORUM_REFUSAL="EVALUATOR_BINDING_MISMATCH")
        query(f"UPDATE writ_ledger.quorum_selection SET eligible=jsonb_set(eligible,'{{ci-two}}','\"group-two\"') WHERE {scoped}")
        assert query("SELECT count(*) FROM writ_ledger.promotion_attestation WHERE record_id='acc-quorum'") == "0"
        docs = json.loads(path.read_bytes())
        original = path.read_bytes()
        docs["second"]["verdict"] = "fail"
        docs["second"]["exit_status"] = 1
        sign(docs["second"],29)
        path.write_bytes(canonical(docs))
        run_quorum(WRIT_QUORUM_REFUSAL="ACCEPTANCE_INCOMPLETE")
        assert query("SELECT count(*) FROM writ_ledger.workflow_revision WHERE workflow='wf-quorum' AND revision>0") == "0"
        path.write_bytes(original)
        run_quorum()
        manifest = json.loads(query(f"SELECT evidence->'quorum' FROM writ_ledger.promotion_receipt WHERE tenant='{T}' AND idempotency_key='quorum'"))
        docs = json.loads(path.read_bytes())
        assert manifest["attempt"] == "attempt-quorum" and manifest["envelope_sha"] == digest(canonical(docs["record"]))
        assert [member["sha"] for member in manifest["members"]] == [digest(canonical(docs[key])) for key in ("attestation","second")]
        assert query("SELECT count(*) FROM writ_ledger.promotion_attestation WHERE record_id='acc-quorum'") == "2"

        # Freeze the scoped attempt independently of record, revision and idempotency labels.
        query("""DO $$ DECLARE collision text;
        BEGIN
            INSERT INTO writ_ledger.promotion_receipt
            SELECT tenant,project,'another-promotion',workflow,revision+1,fingerprint,'another-acceptance',
                acceptance_revision,audit,evidence,seal_key,seal_material,epoch,recorded_by
            FROM writ_ledger.promotion_receipt WHERE idempotency_key='quorum';
            RAISE EXCEPTION 'accepted a second receipt for the committed attempt';
        EXCEPTION WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS collision=CONSTRAINT_NAME;
            IF collision<>'promotion_quorum_attempt_once' THEN RAISE; END IF;
        END $$""")

        data=json.loads((Path(temp) / "input.json").read_bytes())
        data["human"]=True
        r=data["record"]["record"]
        r.update(workflow_id="wf-human",acceptance_record_id="acc-human",acceptance_policy_bundle_sha="sha256:"+"a"*64)
        r["criteria"][0].update(criterion_id="review",evaluator_id="approval-service",evaluator_trust="H",required_class="human")
        del r["record_digest"]
        r["record_digest"]=digest(canonical(r))
        data["record"]["contract_version"]="authenticated-acceptance-record/2"
        data["record"]["evaluations"][0].update(criterion_id="review",evaluator_id="approval-service",
            attestation_id=None,signoff_id="human-id",registry_revision=3)
        sign(data["record"],19)
        req=data["request"];req.update(idempotency_key="human",request_id="human")
        req["action"]["attributes"]["acceptance_record_id"]="acc-human"
        req["action"]["resource"].update(uri="writ-workflow://wf-human",canonical_resource_id=f"workflow:{T}/{P}/wf-human")
        data["entry"].update(evaluator_id="approval-service",criteria=["review"],registry_revision=3,trust="H",**{"class":"human"})
        del data["entry"]["command"]
        policy=data["requirements"]
        policy.update(criteria=[{"criterion_id":"review","required_class":"human"}],acceptance_policy_bundle_sha=r["acceptance_policy_bundle_sha"])
        data["bundle"]["workflow_protection"]["acceptance_policy_bundle_sha"]=r["acceptance_policy_bundle_sha"]
        authorization=digest(canonical({k:v for k,v in data["bundle"].items() if k!="publisher_signature"}))
        query(f"""
            INSERT INTO writ_ledger.authorization_revision VALUES ('{T}','{P}',2,{literal(authorization)},1,'fixture_takeover');
            INSERT INTO writ_ledger.workflow_protection VALUES ('{T}','{P}',2,ARRAY['accepted','deployed'],'[]');
            INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,'wf-human',revision,task,state,snapshot,digest,
                authorization_revision,operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by
                FROM writ_ledger.workflow_revision WHERE workflow='wf-1' AND revision=0;
            INSERT INTO writ_ledger.acceptance_policy_revision SELECT tenant,project,2,{literal(canonical(policy).decode())},
                prerequisites,issued_at,operator_id,issuer,channel,evidence_ref,epoch,recorded_by
                FROM writ_ledger.acceptance_policy_revision WHERE tenant='{T}' AND revision=1;
            INSERT INTO writ_ledger.m4_approver_role VALUES ('{T}','{P}','writ-local','promo-reviewer','human-signoff-role',
                '2026-11-01T00:00:00Z',false,'signoff_authority',false);
            INSERT INTO writ_ledger.m4_approver_role VALUES ('{T}','{P}','writ-local','promo-reviewer','human-revoker-role',
                '2026-11-01T00:00:00Z',false,'revoker',false);
        """)
        path.write_bytes(canonical(data))
        run_quorum()
        assert query("SELECT use_state FROM writ_ledger.m4_revocation WHERE kind='signoff' AND status='consumed'")=="consumed"
        assert query("SELECT count(*) FROM writ_ledger.signoff_use WHERE signoff='human-id' AND record_id='acc-human'")=="1"
        assert query(f"""BEGIN; DELETE FROM writ_ledger.signoff_use WHERE signoff='human-id';
            SET SESSION AUTHORIZATION fixture_worker;
            SELECT promoted_revision IS NULL FROM writ_ledger.read_promoted_workflow({SCOPE},'wf-human'); ROLLBACK""")=="t"

        # A second workflow uses two governed source requests on a fresh leaf.
        # The independently signed current prefix extends the earlier closed root.
        data=json.loads(canonical(data).decode().replace("wf-human","wf-mixed").replace("acc-human","acc-mixed").replace("human-id","mixed-id"))
        r=data["record"]["record"]
        del r["record_digest"]
        r["record_digest"]=digest(canonical(r))
        sign(data["record"],19)
        data["request"].update(request_id="mixed",idempotency_key="mixed")
        prev=json.loads((Path(temp)/"session.json").read_bytes())["session_case"]
        authority=prev["envelope"]["authority"]
        history=prev["heads"][-1]["history"]
        owner=authority["issuer"]
        realm=authority["realm"]
        stages=[]
        members=[]
        for seq,principal,agent_id,session in ((4,"ancestor","mixed-parent-agent","mixed-root"),
                                               (5,"agent:session-1","mixed-leaf-agent","mixed-child")):
            m={"session":{"id":session,"generation":1},"principal":principal,"agent":agent_id,
               "parent":members[-1]["session"] if members else None}
            members.append(m)
            event={"operation":"open","revision":seq,"member":m}
            successor=digest(canonical({"contract":"writ-session-event/1","binding":authority,"previous":history,"event":event}))
            head={"contract":"writ-session-head/1","binding":authority,"principal":{"verified_by":owner},"revision":seq,"history":successor}
            stages.append({"previous":history,"event":event,"head":head})
            history=successor
        chain=digest(canonical({"contract":"writ-delegation-chain/2","tenant":T,"project":P,"members":members}))
        actions=[]
        for idem in ["mixed-one","mixed-two"]:
            raw=json.loads(canonical(data["request"]))
            raw.update(session_id="mixed-child",agent_id="mixed-leaf-agent",parent_session_id="mixed-root",request_id=idem,idempotency_key=idem)
            raw["principal"]["verified_by"]=realm
            env_doc={"contract":"writ-delegated-action/2","authority":authority,"members":members,"session":members[-1]["session"],
                     "principal":{"verified_by":realm},"action_request":raw}
            issuer_doc={"contract":"writ-delegated-request/1","binding":authority,"principal":{"verified_by":owner},
                        "request":digest(canonical(env_doc)),"chain":chain}
            actions.append({"envelope":env_doc,"attestation":issuer_doc})
        data["mixed"]={"stages":stages,"actions":actions}
        query(f"""INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,'wf-mixed',0,task,'verifying',snapshot,digest,
            authorization_revision,operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by FROM writ_ledger.workflow_revision
            WHERE tenant='{T}' AND workflow='wf-human' AND revision=0""")
        path.write_bytes(canonical(data))
        run_quorum()
        assert query("SELECT count(*) FROM writ_ledger.signoff_source WHERE signoff='mixed-id' AND source_doc IS NOT NULL")=="2"
        assert query("SELECT count(*) FROM writ_ledger.signoff_use WHERE signoff='mixed-id' AND record_id='acc-mixed'")=="1"

        # Repeat at the same live issuer head, with a new workflow requiring an M4 grant.
        data=json.loads(canonical(data).decode().replace("wf-mixed","wf-mixed-grant").replace("acc-mixed","acc-mixed-grant")
                        .replace("mixed-id","mixed-grant-id").replace("mixed-one","mixed-grant-one").replace("mixed-two","mixed-grant-two"))
        data["mixed"]["grant_required"]=True
        record=data["record"]["record"]
        record["transition"]["to_state"]="deployed"
        del record["record_digest"]
        record["record_digest"]=digest(canonical(record))
        sign(data["record"],19)
        for packet in data["mixed"]["actions"]:
            packet["envelope"]["action_request"]["action"]["attributes"]["to_state"]="deployed"
            packet["attestation"]["request"]=digest(canonical(packet["envelope"]))
        query(f"""INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,'wf-mixed-grant',0,task,state,snapshot,digest,
            authorization_revision,operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by FROM writ_ledger.workflow_revision
            WHERE tenant='{T}' AND workflow='wf-mixed' AND revision=0""")
        path.write_bytes(canonical(data))
        run_quorum()
        assert query("""SELECT count(*) FROM writ_ledger.m4_read_login
            WHERE idem='late-login' AND status='issued' AND accepted IS NULL AND audit_seq IS NULL""")=="1"
        assert query("""SELECT count(*) FROM writ_ledger.m4_grant_use u JOIN writ_ledger.promotion_receipt r
            ON (u.tenant,u.project,u.promotion_key)=(r.tenant,r.project,r.idempotency_key)
            JOIN writ_ledger.signoff_use h ON h.record_id=r.record_id
            WHERE u.is_promotion AND u.idempotency_key='mixed-grant-one' AND h.signoff='mixed-grant-id'
            AND r.audit ? 'delegation' AND r.audit->>'grant_sha256'='sha256:'||encode(sha256(convert_to(u.grant_label,'UTF8')),'hex')""")=="1"


if __name__ == "__main__":
    main()
