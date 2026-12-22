-- Live facts owned by the D-052 publisher and the evidence-verifying M3 broker.
-- Installation grants neither role. Historic migration tables are never consulted.
BEGIN;
CREATE TABLE writ_ledger.evaluator_publisher (
    tenant text COLLATE "C", project text COLLATE "C", login_role regrole,
    PRIMARY KEY (tenant,project,login_role),
    FOREIGN KEY (tenant,project,login_role) REFERENCES writ_ledger.scope_role
);
CREATE TABLE writ_ledger.promotion_broker (
    tenant text COLLATE "C", project text COLLATE "C", login_role regrole,
    PRIMARY KEY (tenant,project,login_role),
    FOREIGN KEY (tenant,project,login_role) REFERENCES writ_ledger.scope_role
);
CREATE TABLE writ_ledger.evaluator_revision (
    tenant text COLLATE "C", project text COLLATE "C", revision bigint CHECK (revision > 0),
    evaluator text COLLATE "C" NOT NULL, entry text NOT NULL, runner_key text NOT NULL,
    runner_material text NOT NULL, revoked boolean NOT NULL, ceremony_sha text NOT NULL UNIQUE,
    intent_sha text NOT NULL, provenance jsonb NOT NULL, epoch bigint NOT NULL, recorded_by name NOT NULL,
    PRIMARY KEY (tenant,project,revision),
    FOREIGN KEY (tenant,project) REFERENCES writ_migration.writer_admission
);
CREATE INDEX evaluator_history ON writ_ledger.evaluator_revision (tenant,project,evaluator,revision DESC);
CREATE TABLE writ_ledger.promotion_receipt (
    tenant text COLLATE "C", project text COLLATE "C" NOT NULL, idempotency_key text COLLATE "C",
    workflow text COLLATE "C" NOT NULL, revision bigint NOT NULL, fingerprint text NOT NULL,
    record_id text COLLATE "C" NOT NULL CONSTRAINT promotion_record_once UNIQUE, acceptance_revision bigint NOT NULL,
    audit jsonb NOT NULL, evidence jsonb NOT NULL, seal_key text NOT NULL, seal_material text NOT NULL,
    epoch bigint NOT NULL, recorded_by name NOT NULL,
    PRIMARY KEY (tenant,idempotency_key), UNIQUE (tenant,project,workflow,revision),
    FOREIGN KEY (tenant,project,workflow,revision) REFERENCES writ_ledger.workflow_revision,
    FOREIGN KEY (tenant,project,acceptance_revision) REFERENCES writ_ledger.acceptance_policy_revision
);
CREATE TABLE writ_ledger.promotion_attestation (
    attestation_id text COLLATE "C" PRIMARY KEY, record_id text NOT NULL REFERENCES writ_ledger.promotion_receipt(record_id)
);

-- The grant lineage upgrade supplies the matching promotion-spend lookup.
-- Until it is installed, only a grantless receipt can pass readback.
CREATE FUNCTION writ_ledger.promotion_spend_intact(receipt writ_ledger.promotion_receipt)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT receipt.audit->>'grant_sha256' IS NULL;
$$;
REVOKE ALL ON FUNCTION writ_ledger.promotion_spend_intact(writ_ledger.promotion_receipt) FROM PUBLIC;

-- Recheck the immutable owner audit and exact consumed set before returning a
-- protected receipt to replay, workflow or effect callers.
CREATE FUNCTION writ_ledger.promotion_intact(receipt writ_ledger.promotion_receipt)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS (SELECT FROM writ_ledger.enterprise_audit_anchor a WHERE
        (a.tenant,a.project,a.kind,a.source_id)=(receipt.tenant,receipt.project,'protected_promotion',receipt.record_id)
        AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL)
        AND writ_ledger.promotion_spend_intact(receipt) AND jsonb_typeof(receipt.evidence->'consumed')='array'
        AND ARRAY(SELECT jsonb_array_elements_text(receipt.evidence->'consumed') ORDER BY 1)=
            ARRAY(SELECT a.attestation_id FROM writ_ledger.promotion_attestation a WHERE a.record_id=receipt.record_id ORDER BY 1);
$$;
REVOKE ALL ON FUNCTION writ_ledger.promotion_intact(writ_ledger.promotion_receipt) FROM PUBLIC;

CREATE FUNCTION writ_ledger.read_promoted_workflow(t text,p text,s text,g text,e bigint,w text)
RETURNS TABLE(epoch bigint,revision bigint,task text,state text,snapshot text,digest text,
    promoted_revision bigint,record_id text,promoted_snapshot text,promoted_digest text,acceptance_sha text,authorization_sha text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    SELECT r.* INTO STRICT epoch,revision,task,state,snapshot,digest FROM writ_ledger.read_workflow(t,p,s,g,e,w) r;
    IF epoch=e AND revision IS NOT NULL THEN
        SELECT r.revision,r.record_id,h.snapshot,h.digest,ap.requirements::jsonb->>'acceptance_policy_bundle_sha',a.bundle_sha
        INTO promoted_revision,record_id,promoted_snapshot,promoted_digest,acceptance_sha,authorization_sha
        FROM (SELECT receipt.* FROM writ_ledger.promotion_receipt receipt WHERE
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

CREATE FUNCTION writ_ledger.promotion_key_current(t text,p text,s text,g text,e bigint,id text,material text)
RETURNS TABLE(epoch bigint,active boolean)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT k.epoch, NOT k.revoked AND EXISTS(SELECT FROM writ_ledger.key_registry r
        WHERE (r.key_id,r.material_digest)=(id,material) AND r.purpose IN ('runner-attestation','acceptance-record'))
    FROM writ_ledger.key_revoked(t,p,s,g,e,id,material) k;
$$;
REVOKE ALL ON FUNCTION writ_ledger.promotion_key_current(text,text,text,text,bigint,text,text) FROM PUBLIC;

CREATE FUNCTION writ_ledger.publish_evaluator(t text,p text,s text,g text,e bigint,expected bigint,
    evaluator_id text,publication text,key_id text,material text,ceremony text,intent text,provenance text)
RETURNS TABLE(epoch bigint,outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE head bigint; prior writ_ledger.evaluator_revision; doc jsonb:=publication::jsonb;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RAISE EXCEPTION 'current evaluator required'; END IF;
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.evaluator_publisher c WHERE (c.tenant,c.project,c.login_role)=(t,p,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'evaluator publisher required' USING ERRCODE='42501'; END IF;
    SELECT coalesce(max(r.revision),0) INTO head FROM writ_ledger.evaluator_revision r WHERE (r.tenant,r.project)=(t,p);
    IF head IS DISTINCT FROM expected THEN outcome:='revision'; RETURN NEXT; RETURN; END IF;
    IF head>0 AND NOT EXISTS (SELECT FROM writ_ledger.evaluator_revision r JOIN writ_ledger.enterprise_audit_anchor a
        ON (a.tenant,a.project,a.kind,a.source_id)=(r.tenant,r.project,'evaluator_publication',r.ceremony_sha)
        WHERE (r.tenant,r.project,r.revision)=(t,p,head) AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL)
        THEN RAISE EXCEPTION 'incomplete evaluator publication head'; END IF;
    IF publication IS NOT NULL THEN
        IF (doc#>>'{scope,tenant_id}',doc#>>'{scope,project_id}',doc->>'evaluator_id',
            (doc->>'registry_revision')::bigint,doc->>'status',doc#>>'{attestation,key_id}')
            IS DISTINCT FROM (t,p,evaluator_id,head+1,'active'::text,key_id) THEN
            RAISE EXCEPTION 'incorrect evaluator publication';
        END IF;
        PERFORM FROM writ_ledger.key_revoked(t,p,s,g,e,'runner-attestation/'||key_id,material) k WHERE k.revoked=false;
        IF NOT FOUND OR NOT EXISTS(SELECT FROM writ_ledger.key_registry k WHERE
            (k.key_id,k.purpose,k.material_digest)=('runner-attestation/'||publish_evaluator.key_id,'runner-attestation',material)) THEN outcome:='key'; RETURN NEXT; RETURN; END IF;
    ELSE
        SELECT r.* INTO prior FROM writ_ledger.evaluator_revision r WHERE (r.tenant,r.project,r.evaluator)=(t,p,evaluator_id)
            ORDER BY r.revision DESC LIMIT 1;
        IF NOT FOUND THEN outcome:='unknown'; RETURN NEXT; RETURN; END IF;
        IF prior.revoked THEN outcome:='revoked'; RETURN NEXT; RETURN; END IF;
    END IF;
    IF EXISTS(SELECT FROM writ_ledger.evaluator_revision r WHERE r.ceremony_sha=ceremony) THEN
        outcome:='ceremony'; RETURN NEXT; RETURN;
    END IF;
    INSERT INTO writ_ledger.evaluator_revision VALUES(t,p,head+1,evaluator_id,coalesce(publication,prior.entry),
        coalesce(prior.runner_key,key_id),coalesce(prior.runner_material,material),publication IS NULL,ceremony,intent,provenance::jsonb,e,session_user)
        ON CONFLICT(ceremony_sha) DO NOTHING;
    IF NOT FOUND THEN outcome:='ceremony'; RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.enterprise_audit_anchor a WHERE (a.tenant,a.project,a.kind,a.source_id)=(t,p,'evaluator_publication',ceremony);
    IF NOT FOUND THEN RAISE EXCEPTION 'missing evaluator audit'; END IF;
    outcome:='committed';
    RETURN NEXT;
END;
$$;

-- Durable D-052 discovery after a publisher lost its commit acknowledgement.
CREATE FUNCTION writ_ledger.read_evaluator_publication(t text,p text,s text,g text,e bigint,intent text)
RETURNS TABLE(epoch bigint,revision bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch=e THEN
        PERFORM FROM writ_ledger.evaluator_publisher c WHERE (c.tenant,c.project,c.login_role)=(t,p,session_user::regrole) FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'evaluator publisher required' USING ERRCODE='42501'; END IF;
        SELECT r.revision INTO revision FROM writ_ledger.evaluator_revision r JOIN writ_ledger.enterprise_audit_anchor a
            ON (a.tenant,a.project,a.kind,a.source_id)=(r.tenant,r.project,'evaluator_publication',r.ceremony_sha)
            WHERE (r.tenant,r.project,r.intent_sha)=(t,p,intent) AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL;
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.read_evaluator_publication(text,text,text,text,bigint,text) FROM PUBLIC;

CREATE FUNCTION writ_ledger.read_promotion_receipt(t text,p text,s text,g text,e bigint,k text)
RETURNS TABLE(epoch bigint,fingerprint text,workflow text,revision bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch=e THEN
        IF EXISTS(SELECT FROM writ_ledger.promotion_receipt r WHERE (r.tenant,r.project,r.idempotency_key)=(t,p,k)
            AND writ_ledger.promotion_intact(r) IS DISTINCT FROM true) THEN RAISE EXCEPTION 'incomplete promotion'; END IF;
        SELECT CASE WHEN r.project=p THEN r.fingerprint ELSE '' END,
            CASE WHEN r.project=p THEN r.workflow ELSE '' END,
            CASE WHEN r.project=p THEN r.revision ELSE 0 END INTO fingerprint,workflow,revision
            FROM writ_ledger.promotion_receipt r WHERE (r.tenant,r.idempotency_key)=(t,k);
    END IF;
    RETURN NEXT;
END;
$$;

CREATE FUNCTION writ_ledger.promotion_inputs(t text,p text,s text,g text,e bigint,record_ref text,ids text[],evaluators text[])
RETURNS TABLE(epoch bigint,requirements text,prerequisites text,used boolean,consumed text[],registry text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RAISE EXCEPTION 'current promotion inputs required'; END IF;
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch=e THEN
        SELECT a.requirements,a.prerequisites::text INTO requirements,prerequisites FROM writ_ledger.acceptance_policy_revision a
            WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
        SELECT EXISTS(SELECT FROM writ_ledger.promotion_receipt r WHERE (r.tenant,r.project,r.record_id)=(t,p,record_ref)) INTO used;
        SELECT ARRAY(SELECT a.attestation_id FROM writ_ledger.promotion_attestation a JOIN writ_ledger.promotion_receipt r USING(record_id) WHERE (r.tenant,r.project)=(t,p) AND a.attestation_id=ANY(ids)) INTO consumed;
        SELECT coalesce(jsonb_agg(jsonb_build_object('id',r.evaluator,'entry',r.entry,'revoked',r.revoked,
            'key',r.runner_key,'material',r.runner_material,'anchored',EXISTS(
            SELECT FROM writ_ledger.enterprise_audit_anchor a WHERE (a.tenant,a.project,a.kind,a.source_id)=
                (r.tenant,r.project,'evaluator_publication',r.ceremony_sha) AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL))), '[]'::jsonb)::text INTO registry FROM (
            SELECT DISTINCT ON (v.evaluator) v.* FROM writ_ledger.evaluator_revision v
            WHERE (v.tenant,v.project)=(t,p) AND v.evaluator=ANY(evaluators) ORDER BY v.evaluator,v.revision DESC
        ) r;
    END IF;
    RETURN NEXT;
END;
$$;

-- Grant only to the broker process which constructs a checked PromotionWrite.
-- The broker holds the snapshot/evidence and policy guards through commit.
CREATE FUNCTION writ_ledger.commit_protected_promotion(t text,p text,s text,g text,e bigint,
    seal text,material text,body text,bundle text,policy_sha text,ids text[],decision_audit text,issued_at text,proof text,grant_label text DEFAULT NULL,expected_binding text DEFAULT NULL)
RETURNS TABLE(epoch bigint,outcome text,grant_expires_at text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE request jsonb:=body::jsonb; attrs jsonb:=request#>'{action,attributes}'; audit jsonb:=decision_audit::jsonb;
    w text; k text:=request->>'idempotency_key'; rec text:=attrs->>'acceptance_record_id';
    fp text:='sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex');
    head writ_ledger.workflow_revision; auth writ_ledger.authorization_revision;
    policy writ_ledger.acceptance_policy_revision; verified record; evidence jsonb:=proof::jsonb;
    grant_result record;
    criterion jsonb; evaluation jsonb; published writ_ledger.evaluator_revision; att jsonb; collision text; required_ids text[]:=ARRAY[]::text[];
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RAISE EXCEPTION 'current promotion required'; END IF;
    SELECT * INTO STRICT verified FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,seal,material,k,fp,grant_label);
    epoch:=verified.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.promotion_broker b WHERE (b.tenant,b.project,b.login_role)=(t,p,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'promotion broker required' USING ERRCODE='42501'; END IF;
    IF NOT verified.seal_current THEN outcome:='seal'; RETURN NEXT; RETURN; END IF;
    w:=writ_ledger.action_workflow(t,p,request);
    IF (request->>'tenant_id',request->>'project_id',request#>>'{action,kind}',request#>>'{action,resource,canonical_resource_id}')
        IS DISTINCT FROM (t,p,'workflow.transition'::text,'workflow:'||t||'/'||p||'/'||w) OR w IS NULL OR rec IS NULL
        OR (audit->>'tenant',audit->>'project',audit->>'workflow',audit->>'record',audit->>'fingerprint',
            audit->>'authorization_policy',audit->>'grant_sha256') IS DISTINCT FROM (t,p,w,rec,fp,bundle,'sha256:'||encode(sha256(convert_to(grant_label,'UTF8')),'hex'))
        THEN RAISE EXCEPTION 'incorrect protected promotion binding'; END IF;
    SELECT a.* INTO auth FROM writ_ledger.authorization_revision a WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
    SELECT a.* INTO policy FROM writ_ledger.acceptance_policy_revision a WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
    IF bundle IS NULL OR bundle IS DISTINCT FROM auth.bundle_sha OR policy_sha IS NULL
        OR policy_sha IS DISTINCT FROM (policy.requirements::jsonb->>'acceptance_policy_bundle_sha')
        OR NOT EXISTS(SELECT FROM writ_ledger.workflow_protection x WHERE (x.tenant,x.project,x.authorization_revision)=(t,p,auth.revision)
            AND ((attrs->>'to_state')=ANY(x.protected_states) OR EXISTS (SELECT FROM jsonb_array_elements(x.protected_edges) z(edge)
                WHERE (z.edge->>'from_state',z.edge->>'to_state')=(attrs->>'from_state',attrs->>'to_state'))))
        THEN outcome:='policy'; RETURN NEXT; RETURN; END IF;
    SELECT r.* INTO head FROM writ_ledger.workflow_revision r WHERE (r.tenant,r.project,r.workflow)=(t,p,w) ORDER BY r.revision DESC LIMIT 1;
    IF head.revision IS NULL OR (head.revision,head.state,head.snapshot,head.digest) IS DISTINCT FROM
        ((request->>'expected_state_revision')::bigint,attrs->>'from_state',attrs->>'artifact_snapshot_id',attrs->>'artifact_digest')
        THEN outcome:='revision'; RETURN NEXT; RETURN; END IF;
    IF NOT EXISTS (SELECT FROM writ_ledger.promotion_key_current(t,p,s,g,e,'acceptance-record/'||(evidence->>'record_key'),evidence->>'record_material') key WHERE key.active)
        OR (evidence->>'record_sha') IS NULL OR (evidence->>'record_sha') !~ '^sha256:[0-9a-f]{64}$' THEN
        outcome:='record'; RETURN NEXT; RETURN;
    END IF;
    IF jsonb_typeof(policy.requirements::jsonb->'criteria') IS DISTINCT FROM 'array'
        OR jsonb_array_length(policy.requirements::jsonb->'criteria')=0 THEN outcome:='policy'; RETURN NEXT; RETURN; END IF;
    FOR criterion IN SELECT value FROM jsonb_array_elements(policy.requirements::jsonb->'criteria') LOOP
        SELECT item INTO evaluation FROM jsonb_array_elements(evidence->'evaluations') item WHERE item->>'criterion'=criterion->>'criterion_id';
        SELECT r.* INTO published FROM writ_ledger.evaluator_revision r WHERE
            (r.tenant,r.project,r.evaluator)=(t,p,evaluation->>'evaluator') ORDER BY r.revision DESC LIMIT 1;
        IF NOT FOUND OR published.revoked OR NOT EXISTS(
            SELECT FROM writ_ledger.enterprise_audit_anchor a WHERE (a.tenant,a.project,a.kind,a.source_id)=
                (t,p,'evaluator_publication',published.ceremony_sha) AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL)
            OR (published.revision,published.entry::jsonb->>'class',
            published.entry::jsonb->>'evaluator_version',published.entry::jsonb->>'implementation_digest',published.entry::jsonb->>'environment_digest')
            IS DISTINCT FROM ((evaluation->>'revision')::bigint,criterion->>'required_class',
            evaluation->>'version',evaluation->>'implementation',evaluation->>'environment')
            OR NOT (published.entry::jsonb->'criteria') ? (criterion->>'criterion_id')
            OR NOT EXISTS (SELECT FROM writ_ledger.promotion_key_current(t,p,s,g,e,'runner-attestation/'||published.runner_key,published.runner_material) key WHERE key.active)
            OR criterion->>'required_class'='human' THEN outcome:='registry'; RETURN NEXT; RETURN; END IF;
        IF criterion->>'required_class'='mechanical' THEN
            SELECT item INTO att FROM jsonb_array_elements(evidence->'attestations') item WHERE item->>'id'=evaluation->>'attestation';
            IF NOT FOUND OR (att->>'key',att->>'material') IS DISTINCT FROM (published.runner_key,published.runner_material)
                OR (att->>'sha') IS NULL OR (att->>'sha') !~ '^sha256:[0-9a-f]{64}$' THEN outcome:='registry'; RETURN NEXT; RETURN; END IF;
            required_ids:=array_append(required_ids,att->>'id');
        END IF;
    END LOOP;
    IF ARRAY(SELECT unnest(required_ids) ORDER BY 1) IS DISTINCT FROM ARRAY(SELECT unnest(ids) ORDER BY 1) THEN
        outcome:='registry'; RETURN NEXT; RETURN;
    END IF;
    IF grant_label IS NOT NULL THEN
        SELECT chk.* INTO STRICT grant_result FROM writ_ledger.check_ordinary_m4_grant(
            t,p,grant_label,request,fp,bundle,expected_binding,issued_at) chk;
        IF grant_result.outcome<>'valid' THEN outcome:='grant_'||grant_result.outcome; RETURN NEXT; RETURN; END IF;
        grant_expires_at:=grant_result.grant_expires_at;
        -- Both effect and promotion consumers serialize the tenant key here.
        -- Promotion completes immediately and never occupies an effect slot.
        PERFORM FROM writ_ledger.tenant_quota q WHERE q.tenant=t FOR UPDATE;
        IF NOT FOUND THEN outcome:='grant_authority'; RETURN NEXT; RETURN; END IF;
        IF EXISTS (SELECT FROM writ_ledger.m4_grant_use u WHERE (u.tenant,u.project,u.grant_label)=(t,p,commit_protected_promotion.grant_label))
            THEN outcome:='grant_exhausted'; RETURN NEXT; RETURN; END IF;
        IF EXISTS (SELECT FROM writ_ledger.execution_receipt r WHERE (r.tenant,r.idempotency_key)=(t,k))
            OR EXISTS (SELECT FROM writ_ledger.m4_grant_use u WHERE (u.tenant,u.idempotency_key)=(t,k))
            THEN outcome:='grant_conflict'; RETURN NEXT; RETURN; END IF;
    END IF;
    INSERT INTO writ_ledger.workflow_revision VALUES(t,p,w,head.revision+1,head.task,attrs->>'to_state',head.snapshot,head.digest,
        auth.revision,request#>>'{principal,id}','broker','sealed-promotion',fp,issued_at,e,session_user);
    IF NOT FOUND THEN RAISE EXCEPTION 'workflow advance failed'; END IF;
    INSERT INTO writ_ledger.promotion_receipt VALUES(t,p,k,w,head.revision+1,fp,rec,policy.revision,audit,evidence||jsonb_build_object('consumed',ids),seal,material,e,session_user);
    IF NOT FOUND THEN RAISE EXCEPTION 'receipt missing'; END IF;
    INSERT INTO writ_ledger.promotion_attestation SELECT id,rec FROM unnest(ids) id;
    IF (SELECT count(*) FROM writ_ledger.promotion_attestation a WHERE a.record_id=rec) IS DISTINCT FROM cardinality(ids)::bigint
        THEN RAISE EXCEPTION 'attestation consumption incomplete'; END IF;
    PERFORM FROM writ_ledger.enterprise_audit_anchor a WHERE (a.tenant,a.project,a.kind,a.source_id)=(t,p,'protected_promotion',rec);
    IF NOT FOUND THEN RAISE EXCEPTION 'missing promotion audit'; END IF;
    IF grant_label IS NOT NULL THEN
        INSERT INTO writ_ledger.m4_grant_use(tenant,project,grant_label,idempotency_key,is_promotion)
            VALUES(t,p,grant_label,k,true);
        IF NOT FOUND THEN RAISE EXCEPTION 'promotion grant use missing'; END IF;
    END IF;
    outcome:='committed'; RETURN NEXT;
EXCEPTION WHEN unique_violation THEN
    -- Includes collisions with another admission scope. PostgreSQL rolls
    -- this entire function's writes back before entering the handler.
    GET STACKED DIAGNOSTICS collision = CONSTRAINT_NAME;
    CASE collision
        WHEN 'promotion_receipt_pkey' THEN outcome:='conflict';
        WHEN 'promotion_record_once' THEN outcome:='record_replayed';
        WHEN 'promotion_attestation_pkey' THEN outcome:='attestation_replayed';
        ELSE RAISE;
    END CASE;
    epoch:=e; RETURN NEXT;
END;
$$;
-- The body-bearing worker routine authenticates the fingerprint and takes the
-- workflow fence before calling this private check at both reserve and dispatch.
CREATE FUNCTION writ_ledger.promotion_effect_ready(t text,p text,request jsonb,bundle text,policy writ_ledger.acceptance_policy_revision)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM LATERAL (
            SELECT h.* FROM writ_ledger.workflow_revision h
            WHERE (h.tenant,h.project,h.workflow)=(t,p,request#>>'{action,attributes,workflow_id}')
            ORDER BY h.revision DESC LIMIT 1
        ) head CROSS JOIN LATERAL (
            SELECT r.* FROM writ_ledger.promotion_receipt r
            WHERE (r.tenant,r.project,r.workflow)=(t,p,head.workflow) ORDER BY r.revision DESC LIMIT 1
        ) receipt JOIN writ_ledger.workflow_revision promoted ON (promoted.tenant,promoted.project,promoted.workflow,promoted.revision)=(receipt.tenant,receipt.project,receipt.workflow,receipt.revision)
        JOIN writ_ledger.authorization_revision auth ON (auth.tenant,auth.project,auth.revision)=(t,p,promoted.authorization_revision)
        JOIN writ_ledger.acceptance_policy_revision acceptance ON (acceptance.tenant,acceptance.project,acceptance.revision)=(t,p,receipt.acceptance_revision)
        WHERE writ_ledger.promotion_intact(receipt::writ_ledger.promotion_receipt) AND (policy.prerequisites->(request#>>'{action,kind}')) ? head.state
            AND (head.snapshot,head.digest)=(promoted.snapshot,promoted.digest)
            AND (head.snapshot,head.digest,'promotion:'||head.workflow||':'||receipt.revision)=
                (request#>>'{action,attributes,artifact_snapshot_id}',request#>>'{action,attributes,artifact_digest}',request#>>'{action,attributes,promotion_receipt_id}')
            AND auth.bundle_sha=bundle AND acceptance.requirements::jsonb->>'acceptance_policy_bundle_sha'=
                policy.requirements::jsonb->>'acceptance_policy_bundle_sha'
    );
$$;
REVOKE ALL ON FUNCTION writ_ledger.promotion_effect_ready(text,text,jsonb,text,writ_ledger.acceptance_policy_revision) FROM PUBLIC;
REVOKE ALL ON FUNCTION writ_ledger.publish_evaluator(text,text,text,text,bigint,bigint,text,text,text,text,text,text,text),
    writ_ledger.read_promotion_receipt(text,text,text,text,bigint,text),
    writ_ledger.promotion_inputs(text,text,text,text,bigint,text,text[],text[]),
    writ_ledger.commit_protected_promotion(text,text,text,text,bigint,text,text,text,text,text,text[],text,text,text,text,text) FROM PUBLIC;
CREATE OR REPLACE FUNCTION writ_ledger.reserve_allowed_body(
    t text,p text,s text,g text,e bigint,seal text,material text,k text,fp text,kind text,bundle text,body text
) RETURNS TABLE(epoch bigint, outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    verified record;
    auth writ_ledger.authorization_revision;
    acceptance writ_ledger.acceptance_policy_revision;
    quota writ_ledger.tenant_quota;
    prior writ_ledger.execution_receipt;
BEGIN
    SELECT * INTO STRICT verified FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,seal,material,k,fp,NULL);
    epoch := verified.epoch;
    IF epoch IS DISTINCT FROM e OR epoch IS NULL THEN RETURN NEXT; RETURN; END IF;
    IF NOT verified.seal_current THEN outcome := 'seal'; RETURN NEXT; RETURN; END IF;
    SELECT a.* INTO auth FROM writ_ledger.authorization_revision a
        WHERE a.tenant=t AND a.project=p ORDER BY a.revision DESC LIMIT 1;
    SELECT a.* INTO acceptance FROM writ_ledger.acceptance_policy_revision a
        WHERE a.tenant=t AND a.project=p ORDER BY a.revision DESC LIMIT 1;
    IF auth.bundle_sha IS NULL OR auth.bundle_sha IS DISTINCT FROM bundle OR acceptance.revision IS NULL
       OR (acceptance.prerequisites ? kind AND (body IS NULL OR fp IS DISTINCT FROM 'sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex')
            OR NOT writ_ledger.promotion_effect_ready(t,p,body::jsonb,bundle,acceptance))) THEN
        outcome := 'authority'; RETURN NEXT; RETURN;
    END IF;
    SELECT q.* INTO STRICT quota FROM writ_ledger.tenant_quota q WHERE q.tenant=t FOR UPDATE;
    -- The tenant-wide idempotency key can be occupied by a concurrent project.
    -- Reread after acquiring quota, which every receipt writer holds.
    SELECT r.* INTO prior FROM writ_ledger.execution_receipt r WHERE r.tenant=t AND r.idempotency_key=k;
    IF FOUND THEN
        IF (prior.project,prior.fingerprint,prior.grant_label) IS DISTINCT FROM (p,fp,NULL::text) THEN
            outcome := 'conflict'; RETURN NEXT; RETURN;
        END IF;
        IF prior.status<>'reserved' OR NOT EXISTS (
            SELECT FROM writ_ledger.allow_reservation_event a WHERE a.tenant=t AND a.project=p AND a.idempotency_key=k
        ) THEN outcome := 'authority'; RETURN NEXT; RETURN; END IF;
        outcome := 'resumed';
    ELSE
        IF quota.outstanding >= quota.quota_limit THEN outcome := 'quota'; RETURN NEXT; RETURN; END IF;
        INSERT INTO writ_ledger.execution_receipt(tenant,project,idempotency_key,fingerprint,grant_label,status)
            VALUES(t,p,k,fp,NULL,'reserved');
        IF NOT FOUND THEN RAISE EXCEPTION 'reservation did not persist'; END IF;
        outcome := 'reserved';
    END IF;
    IF NOT EXISTS (SELECT FROM writ_ledger.allow_reservation_event a WHERE
            (a.tenant,a.idempotency_key,a.authorization_revision,a.acceptance_revision,a.epoch,a.seal_key,a.seal_material)
            = (t,k,auth.revision,acceptance.revision,e,seal,material)) THEN
        INSERT INTO writ_ledger.allow_reservation_event VALUES
            (t,p,k,auth.revision,acceptance.revision,seal,material,kind,e,session_user);
        IF NOT FOUND THEN RAISE EXCEPTION 'reservation event did not persist'; END IF;
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.reserve_allowed_body(text,text,text,text,bigint,text,text,text,text,text,text,text) FROM PUBLIC;
CREATE OR REPLACE FUNCTION writ_ledger.dispatch_reserved_allow_body(t text,p text,s text,g text,e bigint,
    seal text,material text,k text,fp text,kind text,bundle text,body text)
RETURNS TABLE(epoch bigint,permit_number bigint,outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE existing record; auth writ_ledger.authorization_revision; policy writ_ledger.acceptance_policy_revision;
BEGIN
    SELECT * INTO STRICT existing FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,seal,material,k,fp,NULL);
    epoch:=existing.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    IF NOT existing.seal_current THEN outcome:='seal'; RETURN NEXT; RETURN; END IF;
    IF existing.status IS DISTINCT FROM 'reserved' THEN outcome:='conflict'; RETURN NEXT; RETURN; END IF;
    IF NOT EXISTS(SELECT FROM writ_ledger.takeover_sink sink WHERE sink.tenant=t AND sink.project=p
        AND sink.sink_login<>session_user::regrole) OR EXISTS(SELECT FROM writ_ledger.sink_drain d
        WHERE (d.tenant,d.project,d.predecessor)=(t,p,e)) THEN outcome:='authority'; RETURN NEXT; RETURN; END IF;
    SELECT a.* INTO auth FROM writ_ledger.authorization_revision a WHERE a.tenant=t AND a.project=p
        ORDER BY a.revision DESC LIMIT 1;
    SELECT a.* INTO policy FROM writ_ledger.acceptance_policy_revision a WHERE a.tenant=t AND a.project=p
        ORDER BY a.revision DESC LIMIT 1;
    IF auth.bundle_sha IS NULL OR auth.bundle_sha IS DISTINCT FROM bundle OR policy.revision IS NULL
        OR (policy.prerequisites ? kind AND (body IS NULL OR fp IS DISTINCT FROM 'sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex')
            OR NOT writ_ledger.promotion_effect_ready(t,p,body::jsonb,bundle,policy))) OR NOT EXISTS(SELECT FROM writ_ledger.allow_reservation_event a WHERE
        (a.tenant,a.project,a.idempotency_key,a.authorization_revision,a.acceptance_revision,a.epoch,a.seal_key,a.seal_material,a.kind)
        =(t,p,k,auth.revision,policy.revision,e,seal,material,dispatch_reserved_allow_body.kind)) THEN outcome:='authority'; RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.tenant_quota q WHERE q.tenant=t FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'dispatch quota missing'; END IF;
    UPDATE writ_ledger.permit_allocator SET next_permit=next_permit+1 WHERE singleton RETURNING next_permit-1 INTO STRICT permit_number;
    UPDATE writ_ledger.execution_receipt r SET status='dispatched',permit=permit_number WHERE
        (r.tenant,r.project,r.idempotency_key,r.fingerprint,r.status)=(t,p,k,fp,'reserved') AND r.grant_label IS NULL;
    IF NOT FOUND OR NOT EXISTS(SELECT FROM writ_ledger.sink_dispatch d WHERE
        (d.tenant,d.project,d.idempotency_key,d.fingerprint,d.permit,d.epoch,d.source_digest,d.staged_digest)=(t,p,k,fp,permit_number,e,s,g)) THEN
        RAISE EXCEPTION 'dispatch not atomically bound to independent sink';
    END IF;
    outcome:='dispatched';
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.dispatch_reserved_allow_body(text,text,text,text,bigint,text,text,text,text,text,text,text) FROM PUBLIC;
COMMIT;
