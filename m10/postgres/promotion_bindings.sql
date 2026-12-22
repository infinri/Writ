-- Apply after protected_promotion.sql to an existing or newly installed coordinator.
-- Replacing the sealed entry points preserves their ACLs. The original
-- fingerprint-only routines continue to refuse promotion-dependent effects.
-- Replace the audit view in place to retain its composite type and all existing
-- sequence, anchor, segment and retention dependencies.
BEGIN;
CREATE OR REPLACE FUNCTION writ_ledger.reserve_sealed_allow(t text,p text,s text,g text,e bigint,
    seal text,material text,k text,body text,bundle text,decision_revision bigint)
RETURNS TABLE(epoch bigint,outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE request jsonb:=body::jsonb; w text; head record; result record;
BEGIN
    w:=writ_ledger.action_workflow(t,p,request);
    SELECT * INTO STRICT head FROM writ_ledger.read_workflow(t,p,s,g,e,w);
    epoch:=head.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    IF (request->>'tenant_id',request->>'project_id',request->>'idempotency_key') IS DISTINCT FROM (t,p,k)
        OR w IS NOT NULL AND (head.revision IS NULL OR head.revision IS DISTINCT FROM decision_revision)
        OR (request->>'expected_state_revision')::bigint IS NOT NULL
            AND (request->>'expected_state_revision')::bigint IS DISTINCT FROM coalesce(head.revision,0) THEN outcome:='revision'; RETURN NEXT; RETURN; END IF;
    IF EXISTS (SELECT FROM writ_ledger.workflow_reservation b WHERE (b.tenant,b.idempotency_key)=(t,k)
        AND (b.project,b.workflow,b.revision) IS DISTINCT FROM (p,w,head.revision)) THEN
        outcome:='revision'; RETURN NEXT; RETURN;
    END IF;
    SELECT * INTO STRICT result FROM writ_ledger.reserve_allowed_body(t,p,s,g,e,seal,material,k,
        'sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex'),request #>> '{action,kind}',bundle,body);
    outcome:=result.outcome;
    IF w IS NOT NULL AND outcome='resumed' AND NOT EXISTS (SELECT FROM writ_ledger.workflow_reservation b
            WHERE (b.tenant,b.project,b.idempotency_key,b.workflow,b.revision)=(t,p,k,w,head.revision)) THEN
        RAISE EXCEPTION 'missing workflow reservation';
    END IF;
    IF w IS NOT NULL AND outcome='reserved' THEN
        INSERT INTO writ_ledger.workflow_reservation VALUES (t,p,k,w,head.revision);
        IF NOT FOUND THEN RAISE EXCEPTION 'inconsistent workflow reservation'; END IF;
    END IF;
    RETURN NEXT;
END;
$$;
CREATE OR REPLACE FUNCTION writ_ledger.dispatch_sealed_allow(t text,p text,s text,g text,e bigint,
    seal text,material text,k text,body text,bundle text,decision_revision bigint)
RETURNS TABLE(epoch bigint,permit_number bigint,outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE request jsonb:=body::jsonb; w text; head record;
BEGIN
    w:=writ_ledger.action_workflow(t,p,request);
    SELECT * INTO STRICT head FROM writ_ledger.read_workflow(t,p,s,g,e,w);
    epoch:=head.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    IF (request->>'tenant_id',request->>'project_id',request->>'idempotency_key') IS DISTINCT FROM (t,p,k)
        OR w IS NOT NULL AND (head.revision IS NULL OR head.revision IS DISTINCT FROM decision_revision
            OR NOT EXISTS (SELECT FROM writ_ledger.workflow_reservation b
                WHERE (b.tenant,b.project,b.idempotency_key,b.workflow,b.revision)=(t,p,k,w,head.revision)))
        OR (request->>'expected_state_revision')::bigint <> coalesce(head.revision,0)
    THEN outcome:='revision'; RETURN NEXT; RETURN; END IF;
    RETURN QUERY SELECT r.* FROM writ_ledger.dispatch_reserved_allow_body(t,p,s,g,e,seal,material,k,
        'sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex'),request #>> '{action,kind}',bundle,body) r;
END;
$$;
CREATE OR REPLACE VIEW writ_ledger.enterprise_audit_facts(tenant,project,kind,source_id,epoch,actor,detail) AS
SELECT tenant,project,'enrollment',enrollment::text,enrolled_epoch,enrolled_by,
    jsonb_build_object('permission',permission,'identity_sha256',
        encode(sha256(convert_to(jsonb_build_array(issuer,subject_id,credential)::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_enrollment
UNION ALL
SELECT tenant,project,'enrollment_withdrawn',enrollment::text,revoked_epoch,revoked_by,
    jsonb_build_object('enrollment',enrollment)
    FROM writ_ledger.enterprise_enrollment WHERE revoked_epoch IS NOT NULL
UNION ALL
SELECT a.tenant,a.project,'enrollment_links',l.enrollment::text,l.epoch,l.recorded_by,
    jsonb_build_object('links_sha256',encode(sha256(convert_to(l.linked::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_enrollment_links l JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
UNION ALL
SELECT a.tenant,a.project,'challenge_issued',c.operation::text,c.issued_epoch,NULL::name,
    jsonb_build_object('enrollment',c.enrollment,'request',c.request_id,'request_digest',c.request_digest,
        'issued_ns',c.issued_ns,'profile_sha256',encode(sha256(convert_to(jsonb_build_array(
        c.issuer,c.audience,c.verifier::oid,c.acr,c.amr,c.max_age_seconds)::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_challenge c JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
    JOIN writ_ledger.approval_request r ON (r.request_id,r.tenant,r.project,r.context_fingerprint)
        =(c.request_id,a.tenant,a.project,c.request_digest)
UNION ALL
SELECT a.tenant,a.project,'challenge_verified',c.operation::text,c.issued_epoch,c.verified_by,
    jsonb_build_object('enrollment',c.enrollment,'request',c.request_id,'verified_ns',c.verified_ns,
        'proof_sha256',encode(sha256(convert_to(jsonb_build_array(c.token_digest,c.auth_time,
        c.token_expires,c.verified_amr)::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_challenge c JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
    JOIN writ_ledger.approval_request r ON (r.request_id,r.tenant,r.project,r.context_fingerprint)
        =(c.request_id,a.tenant,a.project,c.request_digest) WHERE c.verified_by IS NOT NULL
UNION ALL
SELECT a.tenant,a.project,'review_intent',v.operation::text,c.issued_epoch,NULL::name,
    jsonb_build_object('request',c.request_id,'enrollment',c.enrollment,'intent',v.verdict)
    FROM writ_ledger.enterprise_review v JOIN writ_ledger.enterprise_challenge c USING(operation)
    JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
    JOIN writ_ledger.approval_request r ON (r.request_id,r.tenant,r.project,r.context_fingerprint)
        =(c.request_id,a.tenant,a.project,c.request_digest)
UNION ALL
SELECT admitted_tenant,admitted_project,'key_admitted',key_id,admitted_epoch,admitted_by,
    jsonb_build_object('purpose',purpose,'material_digest',material_digest)
    FROM writ_ledger.key_registry WHERE admitted_tenant IS NOT NULL
UNION ALL
SELECT tenant,project,'key_revoked',sequence::text,epoch,recorded_by,
    jsonb_build_object('key_id',key_id,'scope',scope,'purpose',purpose,'material_digest',material_digest,
        'revoked_at',revoked_at,'actor_sha256',encode(sha256(convert_to(actor,'UTF8')),'hex'),
        'reason_sha256',encode(sha256(convert_to(reason,'UTF8')),'hex'))
    FROM writ_ledger.key_revocation
UNION ALL
SELECT tenant,project,'evaluator_publication',ceremony_sha,epoch,recorded_by,
    jsonb_build_object('evaluator',evaluator,'revision',revision,'intent',intent_sha,
        'commitment',encode(sha256(convert_to(to_jsonb(v)::text,'UTF8')),'hex'))
    FROM writ_ledger.evaluator_revision v
UNION ALL
SELECT r.tenant,r.project,CASE WHEN r.record_id IS NULL THEN 'ordinary_transition' ELSE 'protected_promotion' END,
    coalesce(r.record_id,r.fingerprint),r.epoch,r.recorded_by,
    jsonb_build_object('workflow',r.workflow,'revision',r.revision,'fingerprint',r.fingerprint,
        'commitment',encode(sha256(convert_to(jsonb_build_array(to_jsonb(r),to_jsonb(h))::text,'UTF8')),'hex'))
    FROM writ_ledger.promotion_receipt r JOIN writ_ledger.workflow_revision h USING (tenant,project,workflow,revision);

CREATE OR REPLACE TRIGGER audit_evaluator_publication AFTER INSERT ON writ_ledger.evaluator_revision FOR EACH ROW
    EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('ceremony_sha','{evaluator_publication}');
CREATE OR REPLACE TRIGGER audit_protected_promotion AFTER INSERT ON writ_ledger.promotion_receipt FOR EACH ROW
    WHEN (NEW.record_id IS NOT NULL)
    EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('record_id','{protected_promotion}');
CREATE OR REPLACE TRIGGER audit_ordinary_transition AFTER INSERT ON writ_ledger.promotion_receipt FOR EACH ROW
    WHEN (NEW.record_id IS NULL)
    EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('fingerprint','{ordinary_transition}');

COMMIT;
