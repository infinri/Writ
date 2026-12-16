"""Additional signed inputs and disposable M4 enrollment for the same protected reader."""
from copy import deepcopy


def prepare(directory, values, query, canonical, digest, sign):
    data = deepcopy(values)
    envelope = data["record"]
    record = envelope["record"]
    t, p = record["tenant_id"], record["project_id"]
    record.update(workflow_id="wf-grant", acceptance_record_id="acc-grant")
    record["transition"]["to_state"] = "deployed"
    del record["record_digest"]
    record["record_digest"] = digest(canonical(record))
    envelope["evaluations"][0]["attestation_id"] = "att-grant"
    sign(envelope, 19)
    target = f"workflow:{t}/{p}/wf-grant"
    attestation = data["attestation"]
    attestation.update(attestation_id="att-grant", workflow_id="wf-grant",
                       acceptance_record_id="acc-grant", canonical_target=target, transition=record["transition"])
    sign(attestation, 23)
    request = data["request"]
    request.update(request_id="promote-grant", idempotency_key="promote-grant")
    request["action"]["resource"].update(uri="writ-workflow://wf-grant", canonical_resource_id=target)
    request["action"]["attributes"].update(to_state="deployed", acceptance_record_id="acc-grant")
    (directory / "grant.json").write_bytes(canonical(data))
    ordinary = deepcopy(data)
    r = ordinary["request"]
    r.update(request_id="ordinary-grant", idempotency_key="ordinary-grant")
    r["action"]["resource"] = {"uri":"writ-workflow://wf-stage", "canonical_resource_id":f"workflow:{t}/{p}/wf-stage"}
    r["action"]["attributes"] = {"from_state":"verifying", "to_state":"staged"}
    (directory / "ordinary-grant.json").write_bytes(canonical(ordinary))
    query(f"""
        INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,'wf-stage',revision,task,state,
            snapshot,digest,authorization_revision,operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by
            FROM writ_ledger.workflow_revision WHERE (tenant,project,workflow,revision)=('{t}','{p}','wf-1',0);
        INSERT INTO writ_ledger.workflow_revision SELECT tenant,project,'wf-grant',revision,task,state,
            snapshot,digest,authorization_revision,operator_id,issuer,channel,evidence_ref,issued_at,epoch,recorded_by
            FROM writ_ledger.workflow_revision WHERE (tenant,project,workflow,revision)=('{t}','{p}','wf-1',0);
        INSERT INTO writ_ledger.scope_role VALUES ('{t}','{p}','fixture_m4');
        INSERT INTO writ_ledger.m4_profile VALUES ('{t}','{p}','fixture_m4','localhost',
            'http://localhost:8443','approval-listener','writ-host-adapter:fixture');
        INSERT INTO writ_ledger.m4_human VALUES ('{t}','{p}','writ-local','promo-reviewer',
            '2026-11-01T00:00:00Z','writ-local','admin',ARRAY[]::text[],ARRAY[]::text[],false);
        INSERT INTO writ_ledger.m4_passkey VALUES ('{t}','{p}','writ-local','promo-reviewer','promotion-passkey','fixture',false);
        INSERT INTO writ_ledger.m4_approver_role VALUES ('{t}','{p}','writ-local','promo-reviewer',
            'promotion-review-role','2026-11-01T00:00:00Z',false);
    """)


def verify(query, scope, literal):
    assert query("""SELECT count(*) FROM writ_ledger.m4_grant_use u JOIN writ_ledger.promotion_receipt r
        ON (u.tenant,u.project,u.promotion_key)=(r.tenant,r.project,r.idempotency_key)
        WHERE u.is_promotion AND u.execution_key IS NULL AND u.idempotency_key='promote-grant'
        AND r.audit->>'grant_sha256'='sha256:'||encode(sha256(convert_to(u.grant_label,'UTF8')),'hex')""") == "1"
    assert query("SELECT count(*) FROM writ_ledger.execution_receipt WHERE idempotency_key='promote-grant'") == "0"
    label = query("SELECT grant_label FROM writ_ledger.m4_grant_use WHERE is_promotion AND idempotency_key='promote-grant'")
    assert query(f"""SET SESSION AUTHORIZATION fixture_m4;
        SELECT use_state FROM writ_ledger.m4_revoke_target({scope},'grant',{literal(label)},'')""") == "promoted"
    assert query(f"""BEGIN;
        DELETE FROM writ_ledger.m4_grant_use WHERE is_promotion AND idempotency_key='promote-grant';
        SET SESSION AUTHORIZATION fixture_worker;
        SELECT promoted_revision IS NULL FROM writ_ledger.read_promoted_workflow({scope},'wf-grant');
        ROLLBACK""") == "t"
