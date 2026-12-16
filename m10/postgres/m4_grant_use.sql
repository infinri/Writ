-- Install after m4_ceremony, allow_reservation and allow_dispatch. Only the
-- broker worker needs EXECUTE. It receives no rights on ceremony or grant rows.
BEGIN;
CREATE TABLE IF NOT EXISTS writ_ledger.m4_grant_use (
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    grant_label text COLLATE "C" NOT NULL,
    idempotency_key text COLLATE "C" NOT NULL,
    is_promotion boolean NOT NULL DEFAULT false,
    PRIMARY KEY (tenant,project,grant_label),
    UNIQUE (tenant,idempotency_key),
    FOREIGN KEY (tenant,idempotency_key)
        REFERENCES writ_ledger.execution_receipt (tenant,idempotency_key)
);

-- Common D-066 use-time validation. The caller holds its admitted project
-- fence. The shared identity lock orders every use against global withdrawal.
CREATE OR REPLACE FUNCTION writ_ledger.check_ordinary_m4_grant(
    t text,p text,label text,request jsonb,fp text,bundle text,expected_binding text,observed text
) RETURNS TABLE(outcome text,grant_expires_at text)
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE live record; floor_ns numeric; realm text:=request#>>'{principal,verified_by}';
    agent text:=request->>'agent_id'; kind text:=request#>>'{action,kind}';
BEGIN
    PERFORM FROM writ_ledger.m4_identity_fence i WHERE i.singleton FOR SHARE;
    IF NOT FOUND THEN outcome:='authority'; RETURN NEXT; RETURN; END IF;
    SELECT a.* INTO live FROM writ_ledger.current_m4_grant(t,p,label) a;
    IF NOT FOUND THEN outcome := 'unknown'; RETURN NEXT; RETURN; END IF;
    IF live.revoked IS DISTINCT FROM false THEN outcome := 'revoked'; RETURN NEXT; RETURN; END IF;
    -- The pending writer supplies the displayed action and the D-012 digest
    -- independently. Verify both against the same sealed body at use.
    IF live.approval_context->'action' IS DISTINCT FROM request->'action'
        OR live.approval_context #>> '{requester,subject}' IS DISTINCT FROM request #>> '{principal,id}'
        OR live.binding IS NULL OR live.binding IS DISTINCT FROM expected_binding
        OR live.policy_bundle_sha IS DISTINCT FROM bundle OR live.requester_issuer IS DISTINCT FROM realm
        OR live.binding::jsonb->>'action_kind' IS DISTINCT FROM kind THEN
        outcome := 'mismatch'; RETURN NEXT; RETURN;
    END IF;
    IF live.agent_subject IS DISTINCT FROM agent
        OR live.agent_issuer IS DISTINCT FROM (CASE WHEN agent IS NOT NULL THEN realm END) THEN
        outcome := 'agent'; RETURN NEXT; RETURN;
    END IF;
    -- D-012 binds every canonical action request member, including the agent
    -- and idempotency key. Only the ordinary stored request is supported.
    IF live.request_fingerprint IS DISTINCT FROM fp THEN outcome := 'mismatch'; RETURN NEXT; RETURN; END IF;
    SELECT f.floor_s::numeric*1000000000+f.floor_ns INTO floor_ns
        FROM writ_ledger.time_floor f WHERE (f.tenant,f.project)=(t,p);
    IF floor_ns IS NULL OR observed IS NULL OR writ_ledger.approval_instant(observed)>floor_ns THEN
        outcome := 'authority'; RETURN NEXT; RETURN;
    END IF;
    IF live.expires_at IS NULL OR writ_ledger.approval_instant(live.expires_at)<=floor_ns THEN
        outcome := 'expired'; RETURN NEXT; RETURN;
    END IF;
    grant_expires_at := live.expires_at;

    outcome:='valid';
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.check_ordinary_m4_grant(text,text,text,jsonb,text,text,text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.use_m4_grant(
    t text,p text,s text,g text,e bigint,seal text,material text,k text,body text,
    kind text,bundle text,label text,phase text,expected_binding text,realm text,agent text,observed text,decision_revision bigint
) RETURNS TABLE(epoch bigint,outcome text,permit_number bigint,grant_expires_at text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    existing record;
    auth writ_ledger.authorization_revision;
    policy writ_ledger.acceptance_policy_revision;
    quota writ_ledger.tenant_quota;
    prior writ_ledger.execution_receipt;
    used_by text;
    used_for_promotion boolean;
    fp text;
    request jsonb;
    workflow_id text;
    workflow_revision bigint;
BEGIN
    -- read_sealed_receipt requires READ COMMITTED and serializes the current
    -- scope, its fence, and the ingress key registry until this transaction ends.
    fp := 'sha256:' || encode(sha256(convert_to(body,'UTF8')),'hex');
    SELECT * INTO STRICT existing FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,seal,material,k,fp,label);
    epoch := existing.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    IF NOT existing.seal_current THEN outcome := 'seal'; RETURN NEXT; RETURN; END IF;
    IF existing.occupied AND existing.status IS DISTINCT FROM 'reserved' THEN
        outcome := 'conflict'; RETURN NEXT; RETURN;
    END IF;
    IF phase IS NULL OR phase NOT IN ('reserve','dispatch') THEN
        RAISE EXCEPTION 'invalid grant use operation';
    END IF;

    request := body::jsonb;
    IF (request->>'tenant_id',request->>'project_id',request->>'idempotency_key',
        request #>> '{action,kind}',request #>> '{principal,verified_by}',request->>'agent_id')
        IS DISTINCT FROM (t,p,k,kind,realm,agent) THEN
        outcome := 'mismatch'; RETURN NEXT; RETURN;
    END IF;
    workflow_id := writ_ledger.action_workflow(t,p,request);
    IF workflow_id IS NOT NULL THEN
        SELECT r.revision INTO workflow_revision FROM writ_ledger.workflow_revision r
            WHERE (r.tenant,r.project,r.workflow)=(t,p,workflow_id) ORDER BY r.revision DESC LIMIT 1;
        IF workflow_revision IS NULL THEN outcome:='workflow_unknown'; RETURN NEXT; RETURN; END IF;
        IF workflow_revision IS DISTINCT FROM decision_revision THEN outcome:='revision'; RETURN NEXT; RETURN; END IF;
    END IF;
    IF (request->>'expected_state_revision')::bigint <> coalesce(workflow_revision,0)
        OR existing.occupied AND workflow_id IS NOT NULL AND NOT EXISTS (
            SELECT FROM writ_ledger.workflow_reservation b WHERE (b.tenant,b.project,b.idempotency_key,b.workflow,b.revision)
            =(t,p,k,workflow_id,workflow_revision)) THEN
        outcome:='revision'; RETURN NEXT; RETURN;
    END IF;
    SELECT a.* INTO auth FROM writ_ledger.authorization_revision a
        WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
    SELECT a.* INTO policy FROM writ_ledger.acceptance_policy_revision a
        WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
    IF auth.bundle_sha IS NULL OR auth.bundle_sha IS DISTINCT FROM bundle
        OR policy.revision IS NULL OR (policy.prerequisites ? kind AND NOT
            writ_ledger.promotion_effect_ready(t,p,request,bundle,policy)) THEN
        outcome := 'authority'; RETURN NEXT; RETURN;
    END IF;
    SELECT chk.outcome,chk.grant_expires_at INTO STRICT outcome,grant_expires_at
        FROM writ_ledger.check_ordinary_m4_grant(t,p,label,request,fp,bundle,expected_binding,observed) chk;
    IF outcome<>'valid' THEN RETURN NEXT; RETURN; END IF;

    SELECT q.* INTO STRICT quota FROM writ_ledger.tenant_quota q WHERE q.tenant=t FOR UPDATE;
    -- A different project might have claimed the tenant key while we waited.
    SELECT r.* INTO prior FROM writ_ledger.execution_receipt r WHERE (r.tenant,r.idempotency_key)=(t,k);
    IF FOUND AND (prior.project,prior.fingerprint,prior.grant_label,prior.status)
        IS DISTINCT FROM (p,fp,label,'reserved'::text) THEN
        outcome := 'conflict'; RETURN NEXT; RETURN;
    END IF;
    SELECT u.idempotency_key,u.is_promotion INTO used_by,used_for_promotion FROM writ_ledger.m4_grant_use u
        WHERE (u.tenant,u.project,u.grant_label)=(t,p,label);
    IF used_for_promotion OR (used_by IS NOT NULL AND used_by<>k) THEN outcome := 'exhausted'; RETURN NEXT; RETURN; END IF;

    -- Another project can use its own grant label under the same tenant key.
    -- Preserve the ordinary conflict result when that key names a promotion use.
    IF EXISTS (SELECT FROM writ_ledger.m4_grant_use u WHERE
        (u.tenant,u.idempotency_key,u.is_promotion)=(t,k,true)) THEN
        outcome:='conflict'; RETURN NEXT; RETURN;
    END IF;

    IF phase='reserve' THEN
        IF prior.tenant IS NULL THEN
            IF quota.outstanding>=quota.quota_limit THEN outcome := 'quota'; RETURN NEXT; RETURN; END IF;
            INSERT INTO writ_ledger.execution_receipt(tenant,project,idempotency_key,fingerprint,grant_label,status)
                VALUES (t,p,k,fp,label,'reserved');
            IF NOT FOUND THEN RAISE EXCEPTION 'grant reservation did not persist'; END IF;
            INSERT INTO writ_ledger.m4_grant_use(tenant,project,grant_label,idempotency_key) VALUES (t,p,label,k);
            IF NOT FOUND THEN RAISE EXCEPTION 'grant use did not persist'; END IF;
            IF workflow_id IS NOT NULL THEN
                INSERT INTO writ_ledger.workflow_reservation VALUES(t,p,k,workflow_id,workflow_revision);
                IF NOT FOUND THEN RAISE EXCEPTION 'workflow reservation missing'; END IF;
            END IF;
            outcome := 'reserved';
        ELSIF used_by=k THEN
            outcome := 'resumed';
        ELSE
            -- Historical receipt or incomplete lineage. It cannot acquire a live use by resume.
            outcome := 'authority'; RETURN NEXT; RETURN;
        END IF;
        INSERT INTO writ_ledger.allow_reservation_event
            VALUES (t,p,k,auth.revision,policy.revision,seal,material,kind,e,session_user)
            ON CONFLICT DO NOTHING;
        IF NOT EXISTS (SELECT FROM writ_ledger.allow_reservation_event a WHERE
            (a.tenant,a.project,a.idempotency_key,a.authorization_revision,a.acceptance_revision,
             a.epoch,a.seal_key,a.seal_material,a.kind)=(t,p,k,auth.revision,policy.revision,e,seal,material,use_m4_grant.kind)) THEN
            RAISE EXCEPTION 'grant reservation event missing';
        END IF;
    ELSE
        IF used_by IS DISTINCT FROM k OR prior.tenant IS NULL OR NOT EXISTS (
            SELECT FROM writ_ledger.allow_reservation_event a WHERE
            (a.tenant,a.project,a.idempotency_key,a.authorization_revision,a.acceptance_revision,
             a.epoch,a.seal_key,a.seal_material,a.kind)=(t,p,k,auth.revision,policy.revision,e,seal,material,use_m4_grant.kind)
        ) OR NOT EXISTS (SELECT FROM writ_ledger.takeover_sink a WHERE (a.tenant,a.project)=(t,p)
            AND a.sink_login<>session_user::regrole) OR EXISTS (SELECT FROM writ_ledger.sink_drain d
            WHERE (d.tenant,d.project,d.predecessor)=(t,p,e)) THEN
            outcome := 'authority'; RETURN NEXT; RETURN;
        END IF;
        UPDATE writ_ledger.permit_allocator SET next_permit=next_permit+1
            WHERE singleton RETURNING next_permit-1 INTO STRICT permit_number;
        UPDATE writ_ledger.execution_receipt r SET status='dispatched',permit=permit_number
            WHERE (r.tenant,r.project,r.idempotency_key,r.fingerprint,r.grant_label,r.status)=(t,p,k,fp,label,'reserved');
        IF NOT FOUND OR NOT EXISTS (SELECT FROM writ_ledger.sink_dispatch d WHERE
            (d.tenant,d.project,d.idempotency_key,d.fingerprint,d.permit,d.epoch,d.source_digest,d.staged_digest)
            =(t,p,k,fp,permit_number,e,s,g)) THEN RAISE EXCEPTION 'grant dispatch not bound to sink'; END IF;
        outcome := 'dispatched';
    END IF;
    RETURN NEXT;
END;
$$;
-- Old clients did not supply the decision revision and therefore cannot use a
-- workflow-bound grant. Keep ordinary M4 use compatible during upgrades.
CREATE OR REPLACE FUNCTION writ_ledger.use_m4_grant(
    t text,p text,s text,g text,e bigint,seal text,material text,k text,body text,
    kind text,bundle text,label text,phase text,expected_binding text,realm text,agent text,observed text
) RETURNS TABLE(epoch bigint,outcome text,permit_number bigint,grant_expires_at text)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT * FROM writ_ledger.use_m4_grant(t,p,s,g,e,seal,material,k,body,kind,bundle,label,phase,
        expected_binding,realm,agent,observed,NULL::bigint);
$$;
REVOKE ALL ON FUNCTION writ_ledger.use_m4_grant(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text,text),
    writ_ledger.use_m4_grant(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text,text,bigint) FROM PUBLIC;
COMMIT;
