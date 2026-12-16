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
    # This fixture starts at verifying and tests the protected accepted destination.
    bundle["workflow_protection"]["protected_transitions"] = []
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
            '{{"file.write":["accepted"]}}','2026-11-07T10:00:00Z','alice','fixture','test','source',1,'fixture_takeover');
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


def downstream():
    def action(phase, receipt, key):
        attrs = {"workflow_id": "wf-1", "artifact_snapshot_id": "snap-1", "artifact_digest": digest(b"immutable fixture"),
                 "promotion_receipt_id": receipt}
        body = canonical({"tenant_id": T, "project_id": P, "idempotency_key": key, "expected_state_revision": 1,
                          "action": {"kind": "file.write", "attributes": attrs, "resource": {"canonical_resource_id": "file:one"}}})
        material = digest(b"writ-key-material/1\0" + bytes([17]) * 32)
        bundle = query(f"SELECT bundle_sha FROM writ_ledger.authorization_revision WHERE tenant='{T}'")
        return query(f"SET SESSION AUTHORIZATION fixture_worker; SELECT outcome FROM writ_ledger.{phase}_sealed_allow("
                     f"{SCOPE},'ingress/promotion','{material}','{key}',{literal(body.decode())},'{bundle}',1)")
    # An incomplete restore must not produce a reusable promotion binding,
    # even when the visible workflow and receipt rows both survived.
    assert query(f"""BEGIN;
        DELETE FROM writ_ledger.promotion_attestation WHERE record_id='acc-1';
        SET SESSION AUTHORIZATION fixture_worker;
        SELECT promoted_revision IS NULL FROM writ_ledger.read_promoted_workflow({SCOPE},'wf-1');
        ROLLBACK""") == "t"
    assert action("reserve", "promotion:wf-1:0", "wrong") == "authority"
    assert action("reserve", "promotion:wf-1:1", "valid") == "reserved"
    assert action("dispatch", "promotion:wf-1:1", "valid") == "dispatched"
    assert action("reserve", "promotion:wf-1:1", "stale") == "reserved"
    query(f"INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,workflow,2,task,state,'next',digest,authorization_revision,"
          f"operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by FROM writ_ledger.workflow_revision WHERE tenant='{T}' AND workflow='wf-1' AND revision=1")
    assert action("dispatch", "promotion:wf-1:1", "stale") == "revision"


def main():
    with tempfile.TemporaryDirectory() as temp:
        fixture(Path(temp))
        env = dict(os.environ, WRIT_PROMOTION_INPUT=str(Path(temp) / "input.json"))
        subprocess.run(["cargo", "test", "--locked", "--manifest-path", str(PROJECT / "Cargo.toml"), "--test",
                        "protected_promotion_live", "--", "--ignored", "--nocapture"], check=True, env=env)
        assert query(f"SELECT count(*) FROM writ_ledger.promotion_receipt WHERE tenant='{T}'") == "2"
        assert query("SELECT count(*) FROM writ_ledger.promotion_attestation WHERE record_id='acc-1'") == "1"
        assert query(f"SELECT count(writ_ledger.read_enterprise_fact(audit_seq)) FROM writ_ledger.enterprise_audit_anchor "
                     f"WHERE tenant='{T}' AND kind IN ('protected_promotion','evaluator_publication')") == "3"
        promotion_grant.verify(query, SCOPE, literal)
        downstream()


if __name__ == "__main__":
    main()
