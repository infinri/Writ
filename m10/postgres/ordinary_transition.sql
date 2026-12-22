-- Upgrade after promotion_bindings (including its ordinary audit trigger).
BEGIN;
ALTER TABLE writ_ledger.promotion_receipt
    ALTER COLUMN record_id DROP NOT NULL, ALTER COLUMN acceptance_revision DROP NOT NULL,
    ADD CONSTRAINT promotion_evidence_kind CHECK (
        (record_id IS NOT NULL AND acceptance_revision IS NOT NULL)
        OR (record_id IS NULL AND acceptance_revision IS NULL AND evidence='{"consumed":[]}'::jsonb
            AND audit->'record' IS NOT DISTINCT FROM 'null'::jsonb AND audit->'criteria' IS NOT DISTINCT FROM '[]'::jsonb));

-- Receipt replay includes every committed transition. Only an accepted
-- protected transition can establish the last protected artifact binding.
CREATE OR REPLACE FUNCTION writ_ledger.promotion_intact(receipt writ_ledger.promotion_receipt)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS (SELECT FROM writ_ledger.enterprise_audit_anchor a WHERE
        (a.tenant,a.project,a.kind,a.source_id)=(receipt.tenant,receipt.project,
            CASE WHEN receipt.record_id IS NULL THEN 'ordinary_transition' ELSE 'protected_promotion' END,
            coalesce(receipt.record_id,receipt.fingerprint))
        AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL)
        AND writ_ledger.promotion_spend_intact(receipt) AND jsonb_typeof(receipt.evidence->'consumed')='array'
        AND ARRAY(SELECT jsonb_array_elements_text(receipt.evidence->'consumed') ORDER BY 1)=
            ARRAY(SELECT a.attestation_id FROM writ_ledger.promotion_attestation a WHERE a.record_id=receipt.record_id ORDER BY 1);
$$;
REVOKE ALL ON FUNCTION writ_ledger.promotion_intact(writ_ledger.promotion_receipt) FROM PUBLIC;

-- Preserve the state-bearing transition across subsequent artifact updates.
-- The workflow row supplies a durable pointer even if a partial restore lost
-- the receipt. The private helper is called under the current scope fence.
CREATE INDEX ordinary_transition_head ON writ_ledger.workflow_revision(tenant,project,workflow,revision DESC)
    WHERE issuer='broker' AND channel='sealed-transition' AND evidence_ref LIKE 'ordinary-transition/1:%';
CREATE FUNCTION writ_ledger.ordinary_state_intact(t text,p text,w text)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT NOT EXISTS (
        SELECT FROM (
            SELECT h.revision,h.evidence_ref FROM writ_ledger.workflow_revision h
            WHERE (h.tenant,h.project,h.workflow)=(t,p,w) AND h.issuer='broker' AND h.channel='sealed-transition'
                AND h.evidence_ref LIKE 'ordinary-transition/1:%' AND h.revision>0
                -- Administrative creation starts at zero. An artifact update
                -- preserves state even if its human provenance uses these strings.
                AND NOT EXISTS (SELECT FROM writ_ledger.workflow_revision prior WHERE
                    (prior.tenant,prior.project,prior.workflow,prior.revision,prior.state)=(t,p,w,h.revision-1,h.state))
            ORDER BY h.revision DESC LIMIT 1
        ) head WHERE NOT EXISTS (
            SELECT FROM writ_ledger.promotion_receipt r WHERE
                (r.tenant,r.project,r.workflow,r.revision)=(t,p,w,head.revision)
                AND r.record_id IS NULL AND head.evidence_ref='ordinary-transition/1:'||r.fingerprint
                AND writ_ledger.promotion_intact(r))
    );
$$;
REVOKE ALL ON FUNCTION writ_ledger.ordinary_state_intact(text,text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.read_workflow(t text,p text,s text,g text,e bigint,w text)
RETURNS TABLE(epoch bigint,revision bigint,task text,state text,snapshot text,digest text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'workflow requires current committed state';
    END IF;
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch=e THEN
        IF NOT writ_ledger.ordinary_state_intact(t,p,w) THEN RAISE EXCEPTION 'ordinary transition history missing'; END IF;
        SELECT r.revision,r.task,r.state,r.snapshot,r.digest INTO revision,task,state,snapshot,digest
            FROM writ_ledger.workflow_revision r WHERE (r.tenant,r.project,r.workflow)=(t,p,w)
            ORDER BY r.revision DESC LIMIT 1;
    END IF;
    RETURN NEXT;
END;
$$;
CREATE OR REPLACE FUNCTION writ_ledger.read_promoted_workflow(t text,p text,s text,g text,e bigint,w text)
RETURNS TABLE(epoch bigint,revision bigint,task text,state text,snapshot text,digest text,
    promoted_revision bigint,record_id text,promoted_snapshot text,promoted_digest text,acceptance_sha text,authorization_sha text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    SELECT r.* INTO STRICT epoch,revision,task,state,snapshot,digest FROM writ_ledger.read_workflow(t,p,s,g,e,w) r;
    IF epoch=e AND revision IS NOT NULL THEN
        SELECT r.revision,r.record_id,h.snapshot,h.digest,ap.requirements::jsonb->>'acceptance_policy_bundle_sha',a.bundle_sha
        INTO promoted_revision,record_id,promoted_snapshot,promoted_digest,acceptance_sha,authorization_sha
        FROM (SELECT receipt.* FROM writ_ledger.promotion_receipt receipt WHERE receipt.record_id IS NOT NULL AND
            (receipt.tenant,receipt.project,receipt.workflow)=(t,p,w) ORDER BY receipt.revision DESC LIMIT 1) r
        JOIN writ_ledger.workflow_revision h USING(tenant,project,workflow,revision)
        JOIN writ_ledger.authorization_revision a ON (a.tenant,a.project,a.revision)=(h.tenant,h.project,h.authorization_revision)
        JOIN writ_ledger.acceptance_policy_revision ap ON (ap.tenant,ap.project,ap.revision)=(r.tenant,r.project,r.acceptance_revision)
        WHERE writ_ledger.promotion_intact(r::writ_ledger.promotion_receipt);
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.read_promoted_workflow(text,text,text,text,bigint,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.promotion_effect_ready(t text,p text,request jsonb,bundle text,policy writ_ledger.acceptance_policy_revision)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM LATERAL (
            SELECT h.* FROM writ_ledger.workflow_revision h
            WHERE (h.tenant,h.project,h.workflow)=(t,p,request#>>'{action,attributes,workflow_id}')
            ORDER BY h.revision DESC LIMIT 1
        ) head CROSS JOIN LATERAL (
            SELECT r.* FROM writ_ledger.promotion_receipt r
            WHERE r.record_id IS NOT NULL AND (r.tenant,r.project,r.workflow)=(t,p,head.workflow) ORDER BY r.revision DESC LIMIT 1
        ) receipt JOIN writ_ledger.workflow_revision promoted ON (promoted.tenant,promoted.project,promoted.workflow,promoted.revision)=(receipt.tenant,receipt.project,receipt.workflow,receipt.revision)
        JOIN writ_ledger.authorization_revision auth ON (auth.tenant,auth.project,auth.revision)=(t,p,promoted.authorization_revision)
        JOIN writ_ledger.acceptance_policy_revision acceptance ON (acceptance.tenant,acceptance.project,acceptance.revision)=(t,p,receipt.acceptance_revision)
        WHERE writ_ledger.ordinary_state_intact(t,p,head.workflow) AND writ_ledger.promotion_intact(receipt::writ_ledger.promotion_receipt) AND (policy.prerequisites->(request#>>'{action,kind}')) ? head.state
            AND (head.snapshot,head.digest)=(promoted.snapshot,promoted.digest)
            AND (head.snapshot,head.digest,'promotion:'||head.workflow||':'||receipt.revision)=
                (request#>>'{action,attributes,artifact_snapshot_id}',request#>>'{action,attributes,artifact_digest}',request#>>'{action,attributes,promotion_receipt_id}')
            AND auth.bundle_sha=bundle AND acceptance.requirements::jsonb->>'acceptance_policy_bundle_sha'=
                policy.requirements::jsonb->>'acceptance_policy_bundle_sha'
    );
$$;
REVOKE ALL ON FUNCTION writ_ledger.promotion_effect_ready(text,text,jsonb,text,writ_ledger.acceptance_policy_revision) FROM PUBLIC;

-- The seal-verifying broker already holds the positive use-time decision.
-- Check its exact current bundle and classification again under the SQL fence.
CREATE FUNCTION writ_ledger.commit_ordinary_transition(
    t text,p text,s text,g text,e bigint,seal text,material text,body text,bundle text,
    decision_audit text,issued_at text,grant_label text,expected_binding text
) RETURNS TABLE(epoch bigint,outcome text,grant_expires_at text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    request jsonb:=body::jsonb; attrs jsonb:=request#>'{action,attributes}';
    audit jsonb:=decision_audit::jsonb; fp text:='sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex');
    k text:=request->>'idempotency_key'; w text; verified record; grant_result record;
    auth writ_ledger.authorization_revision; head writ_ledger.workflow_revision;
    src text:=attrs->>'from_state'; dst text:=attrs->>'to_state'; collision text;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RAISE EXCEPTION 'current transition required'; END IF;
    SELECT * INTO STRICT verified FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,seal,material,k,fp,grant_label);
    epoch:=verified.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.promotion_broker b WHERE (b.tenant,b.project,b.login_role)=(t,p,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'promotion broker required' USING ERRCODE='42501'; END IF;
    IF NOT verified.seal_current THEN outcome:='seal'; RETURN NEXT; RETURN; END IF;
    w:=writ_ledger.action_workflow(t,p,request);
    IF w IS NULL OR src IS NULL OR dst IS NULL OR src=dst OR k IS NULL OR bundle IS NULL
        OR attrs IS DISTINCT FROM jsonb_build_object('from_state',src,'to_state',dst)
        OR request#>'{action,requested_capabilities}' IS DISTINCT FROM '[]'::jsonb
        OR (request->>'tenant_id',request->>'project_id',request#>>'{action,kind}',request#>>'{action,resource,canonical_resource_id}')
            IS DISTINCT FROM (t,p,'workflow.transition'::text,'workflow:'||t||'/'||p||'/'||w)
        OR audit IS DISTINCT FROM jsonb_build_object('tenant',t,'project',p,'workflow',w,'fingerprint',fp,
            'record',NULL,'authorization_policy',bundle,'grant_sha256','sha256:'||encode(sha256(convert_to(grant_label,'UTF8')),'hex'),'criteria','[]'::jsonb)
        THEN RAISE EXCEPTION 'incorrect unprotected transition binding'; END IF;
    SELECT a.* INTO auth FROM writ_ledger.authorization_revision a WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
    IF auth.bundle_sha IS DISTINCT FROM bundle OR NOT EXISTS(
        SELECT FROM writ_ledger.workflow_protection x WHERE (x.tenant,x.project,x.authorization_revision)=(t,p,auth.revision)
            AND NOT dst=ANY(x.protected_states)
            AND NOT EXISTS(SELECT FROM jsonb_array_elements(x.protected_edges) z(edge)
                WHERE (z.edge->>'from_state',z.edge->>'to_state')=(src,dst))
    ) THEN outcome:='policy'; RETURN NEXT; RETURN; END IF;
    SELECT r.* INTO head FROM writ_ledger.workflow_revision r WHERE (r.tenant,r.project,r.workflow)=(t,p,w) ORDER BY r.revision DESC LIMIT 1;
    IF NOT writ_ledger.ordinary_state_intact(t,p,w) THEN RAISE EXCEPTION 'ordinary transition history missing'; END IF;
    IF head.revision IS NULL OR (head.revision,head.state) IS DISTINCT FROM ((request->>'expected_state_revision')::bigint,src)
        THEN outcome:='revision'; RETURN NEXT; RETURN; END IF;
    IF grant_label IS NOT NULL THEN
        SELECT chk.* INTO STRICT grant_result FROM writ_ledger.check_ordinary_m4_grant(t,p,grant_label,request,fp,bundle,expected_binding,issued_at) chk;
        IF grant_result.outcome<>'valid' THEN outcome:='grant_'||grant_result.outcome; RETURN NEXT; RETURN; END IF;
        grant_expires_at:=grant_result.grant_expires_at;
        PERFORM FROM writ_ledger.tenant_quota q WHERE q.tenant=t FOR UPDATE;
        IF NOT FOUND THEN outcome:='grant_authority'; RETURN NEXT; RETURN; END IF;
        IF EXISTS(SELECT FROM writ_ledger.m4_grant_use u WHERE (u.tenant,u.project,u.grant_label)=(t,p,commit_ordinary_transition.grant_label))
            THEN outcome:='grant_exhausted'; RETURN NEXT; RETURN; END IF;
        IF EXISTS(SELECT FROM writ_ledger.execution_receipt r WHERE (r.tenant,r.idempotency_key)=(t,k))
            OR EXISTS(SELECT FROM writ_ledger.m4_grant_use u WHERE (u.tenant,u.idempotency_key)=(t,k))
            THEN outcome:='grant_conflict'; RETURN NEXT; RETURN; END IF;
    END IF;
    INSERT INTO writ_ledger.workflow_revision VALUES(t,p,w,head.revision+1,head.task,dst,head.snapshot,head.digest,
        auth.revision,request#>>'{principal,id}','broker','sealed-transition','ordinary-transition/1:'||fp,issued_at,e,session_user);
    IF NOT FOUND THEN RAISE EXCEPTION 'workflow advance failed'; END IF;
    INSERT INTO writ_ledger.promotion_receipt VALUES(t,p,k,w,head.revision+1,fp,NULL,NULL,audit,'{"consumed":[]}',seal,material,e,session_user);
    IF NOT FOUND OR NOT EXISTS(SELECT FROM writ_ledger.enterprise_audit_anchor a WHERE
        (a.tenant,a.project,a.kind,a.source_id)=(t,p,'ordinary_transition',fp) AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL)
        THEN RAISE EXCEPTION 'missing ordinary transition receipt or audit'; END IF;
    IF grant_label IS NOT NULL THEN
        INSERT INTO writ_ledger.m4_grant_use(tenant,project,grant_label,idempotency_key,is_promotion) VALUES(t,p,grant_label,k,true);
        IF NOT FOUND THEN RAISE EXCEPTION 'transition grant use missing'; END IF;
    END IF;
    outcome:='committed'; RETURN NEXT;
EXCEPTION WHEN unique_violation THEN
    GET STACKED DIAGNOSTICS collision=CONSTRAINT_NAME;
    IF collision<>'promotion_receipt_pkey' THEN RAISE; END IF;
    epoch:=e; outcome:='conflict'; RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.commit_ordinary_transition(text,text,text,text,bigint,text,text,text,text,text,text,text,text) FROM PUBLIC;
COMMIT;
