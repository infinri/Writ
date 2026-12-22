BEGIN;
-- A scope owner may pin the closed membership from a verified signed policy.
-- Empty on installation. The authenticated policy is independently rechecked
-- by the admitted broker, including source completeness and independence.
CREATE TABLE writ_ledger.quorum_selection (
    tenant text NOT NULL, project text NOT NULL, policy_sha text NOT NULL,
    criterion text NOT NULL, eligible jsonb NOT NULL CHECK (jsonb_typeof(eligible)='object'),
    PRIMARY KEY (tenant,project,policy_sha,criterion)
);
REVOKE ALL ON writ_ledger.quorum_selection FROM PUBLIC;

-- Acceptance envelopes and runner IDs may rotate, but the scoped attempt
-- that contributed the quorum may authorize only one workflow transition.
CREATE UNIQUE INDEX promotion_quorum_attempt_once ON writ_ledger.promotion_receipt
    (tenant,project,workflow,((evidence#>>'{quorum,attempt}') COLLATE "C"))
    WHERE evidence ? 'quorum';

CREATE FUNCTION writ_ledger.quorum_pass_ids(t text,p text,s text,g text,e bigint,
    criterion text,class text,eligible jsonb,representative text,members jsonb)
RETURNS text[] LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE member jsonb; published writ_ledger.evaluator_revision; passes text[]:=ARRAY[]::text[];
    seen text[]:=ARRAY[]::text[]; voters jsonb:='[]'; group_name text; independent boolean:=false;
BEGIN
    IF class NOT IN ('mechanical','evidence') OR jsonb_typeof(members) IS DISTINCT FROM 'array'
        OR jsonb_array_length(members) NOT BETWEEN 1 AND 256
        OR (SELECT count(*) FROM jsonb_object_keys(eligible)) NOT BETWEEN 2 AND 16
        THEN RETURN NULL; END IF;
    FOR member IN SELECT value FROM jsonb_array_elements(members) m WHERE m.value->>'criterion'=criterion LOOP
        group_name:=eligible->>(member->>'evaluator');
        IF group_name IS NULL OR group_name='' OR member->>'evaluator'=ANY(seen)
            OR (member->>'verdict') IS NULL OR member->>'verdict' NOT IN ('pass','abstain')
            OR (member->>'sha') IS NULL OR member->>'sha' !~ '^sha256:[0-9a-f]{64}$'
            THEN RETURN NULL; END IF;
        seen:=array_append(seen,member->>'evaluator');
        SELECT r.* INTO published FROM writ_ledger.evaluator_revision r WHERE
            (r.tenant,r.project,r.evaluator)=(t,p,member->>'evaluator') ORDER BY r.revision DESC LIMIT 1;
        IF NOT FOUND OR published.revoked OR (published.revision,published.runner_key,published.runner_material,
            published.entry::jsonb->>'class') IS DISTINCT FROM ((member->>'revision')::bigint,member->>'key',member->>'material',class)
            OR NOT ((published.entry::jsonb->'criteria') ? criterion)
            OR NOT EXISTS (SELECT FROM writ_ledger.enterprise_audit_anchor a WHERE
                (a.tenant,a.project,a.kind,a.source_id)=(t,p,'evaluator_publication',published.ceremony_sha)
                AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL)
            OR NOT EXISTS (SELECT FROM writ_ledger.promotion_key_current(t,p,s,g,e,'runner-attestation/'||published.runner_key,
                published.runner_material) k WHERE k.active)
            THEN RETURN NULL; END IF;
        IF member->>'verdict'='pass' THEN
            independent:=independent OR EXISTS (SELECT FROM jsonb_array_elements(voters) v
                WHERE v->>'group'<>group_name AND v->>'key'<>published.runner_key AND v->>'material'<>published.runner_material);
            voters:=voters||jsonb_build_array(member||jsonb_build_object('group',group_name));
            passes:=array_append(passes,member->>'id');
        END IF;
    END LOOP;
    IF NOT independent OR NOT EXISTS (SELECT FROM jsonb_array_elements(voters) v WHERE v->>'evaluator'=representative)
        THEN RETURN NULL; END IF;
    RETURN passes;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.quorum_pass_ids(text,text,text,text,bigint,text,text,jsonb,text,jsonb) FROM PUBLIC;

-- Grant only to the broker process which constructs a checked PromotionWrite.
-- The broker holds the snapshot/evidence and policy guards through commit.
CREATE OR REPLACE FUNCTION writ_ledger.commit_protected_promotion(t text,p text,s text,g text,e bigint,
    seal text,material text,body text,bundle text,policy_sha text,ids text[],decision_audit text,issued_at text,proof text,grant_label text DEFAULT NULL,expected_binding text DEFAULT NULL)
RETURNS TABLE(epoch bigint,outcome text,grant_expires_at text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
<<promotion>>
DECLARE request jsonb:=body::jsonb; attrs jsonb:=request#>'{action,attributes}'; audit jsonb:=decision_audit::jsonb;
    w text; k text:=request->>'idempotency_key'; rec text:=attrs->>'acceptance_record_id';
    fp text:='sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex');
    head writ_ledger.workflow_revision; auth writ_ledger.authorization_revision;
    policy writ_ledger.acceptance_policy_revision; verified record; evidence jsonb:=proof::jsonb;
    grant_result record;
    floor_ns numeric; signed record; doc jsonb; checked_signoffs text[]:=ARRAY[]::text[]; eligible jsonb; quorum_ids text[]; quorum_seen boolean:=false;
    criterion jsonb; evaluation jsonb; published writ_ledger.evaluator_revision; att jsonb; collision text; required_ids text[]:=ARRAY[]::text[];
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RAISE EXCEPTION 'current promotion required'; END IF;
    SELECT * INTO STRICT verified FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,seal,material,k,fp,grant_label);
    epoch:=verified.epoch;
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.promotion_broker b WHERE (b.tenant,b.project,b.login_role)=(t,p,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'promotion broker required' USING ERRCODE='42501'; END IF;
    IF NOT verified.seal_current THEN outcome:='seal'; RETURN NEXT; RETURN; END IF;
    request:=writ_ledger.session_transition_action(t,p,s,g,e,seal,material,request,audit,grant_label);
    attrs:=request#>'{action,attributes}'; k:=request->>'idempotency_key'; rec:=attrs->>'acceptance_record_id';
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
    -- A concurrent owner pin can introduce a previously absent criterion.
    -- Keep the full selection stable from the first lookup through commit.
    LOCK TABLE writ_ledger.quorum_selection IN SHARE MODE;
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
            THEN outcome:='registry'; RETURN NEXT; RETURN; END IF;
        IF criterion->>'required_class'='human' THEN
            SELECT * INTO signed FROM writ_ledger.promotion_signoff(t,p,s,g,e,evaluation->>'signoff');
            IF NOT FOUND OR signed.withdrawn OR signed.consumed THEN outcome:='signoff'; RETURN NEXT; RETURN; END IF;
            doc:=signed.displayed::jsonb;
            SELECT f.floor_s::numeric*1000000000+f.floor_ns INTO STRICT floor_ns FROM writ_ledger.time_floor f
                WHERE (f.tenant,f.project)=(t,p);
            IF writ_ledger.approval_instant(issued_at)>floor_ns OR writ_ledger.approval_instant(signed.decided_at)>floor_ns
                OR coalesce(writ_ledger.approval_instant(doc->>'expires_at')>floor_ns,false) IS FALSE
                OR writ_ledger.approval_instant(doc->>'expires_at')>writ_ledger.approval_instant(signed.decided_at)+600000000000
                THEN outcome:='signoff_expired'; RETURN NEXT; RETURN; END IF;
            IF (doc->>'tenant_id',doc->>'project_id',doc->>'task_id',doc->>'workflow_id',
                doc->>'acceptance_record_id',doc->>'criterion_id',doc->>'signoff_id',doc->>'artifact_snapshot_id',doc->>'artifact_digest',
                doc#>>'{transition,from_state}',doc#>>'{transition,to_state}',(doc->>'state_revision')::bigint,
                doc->>'acceptance_policy_id',doc->>'acceptance_policy_version',doc->>'acceptance_policy_bundle_sha') IS DISTINCT FROM
                (t,p,head.task,w,rec,criterion->>'criterion_id',evaluation->>'signoff',head.snapshot,head.digest,head.state,attrs->>'to_state',
                head.revision,policy.requirements::jsonb->>'acceptance_policy_id',policy.requirements::jsonb->>'acceptance_policy_version',policy_sha)
                THEN outcome:='signoff'; RETURN NEXT; RETURN; END IF;
            checked_signoffs:=array_append(checked_signoffs,evaluation->>'signoff');
        END IF;
        SELECT q.eligible INTO eligible FROM writ_ledger.quorum_selection q WHERE
            (q.tenant,q.project,q.policy_sha,q.criterion)=(t,p,commit_protected_promotion.policy_sha,promotion.criterion->>'criterion_id') FOR SHARE;
        IF FOUND THEN
            quorum_seen:=true;
            quorum_ids:=writ_ledger.quorum_pass_ids(t,p,s,g,e,criterion->>'criterion_id',criterion->>'required_class',
                eligible,evaluation->>'evaluator',evidence#>'{quorum,members}');
            IF quorum_ids IS NULL THEN outcome:='registry'; RETURN NEXT; RETURN; END IF;
            required_ids:=required_ids||quorum_ids;
        ELSIF criterion->>'required_class'='mechanical' THEN
            SELECT item INTO att FROM jsonb_array_elements(evidence->'attestations') item WHERE item->>'id'=evaluation->>'attestation';
            IF NOT FOUND OR (att->>'key',att->>'material') IS DISTINCT FROM (published.runner_key,published.runner_material)
                OR (att->>'sha') IS NULL OR (att->>'sha') !~ '^sha256:[0-9a-f]{64}$' THEN outcome:='registry'; RETURN NEXT; RETURN; END IF;
            required_ids:=array_append(required_ids,att->>'id');
        END IF;
    END LOOP;
    IF quorum_seen IS DISTINCT FROM (evidence ? 'quorum')
        OR quorum_seen AND (NULLIF(evidence#>>'{quorum,attempt}','') IS NULL
            OR (evidence#>>'{quorum,envelope_sha}' ~ '^sha256:[0-9a-f]{64}$') IS DISTINCT FROM true
            OR EXISTS (SELECT FROM jsonb_array_elements(evidence#>'{quorum,members}') m WHERE NOT EXISTS (
                SELECT FROM writ_ledger.quorum_selection q WHERE (q.tenant,q.project,q.policy_sha,q.criterion)=
                    (t,p,commit_protected_promotion.policy_sha,m->>'criterion'))))
        THEN outcome:='policy'; RETURN NEXT; RETURN; END IF;
    IF ARRAY(SELECT unnest(required_ids) ORDER BY 1) IS DISTINCT FROM ARRAY(SELECT unnest(ids) ORDER BY 1) THEN
        outcome:='registry'; RETURN NEXT; RETURN;
    END IF;
    IF grant_label IS NOT NULL THEN
        IF audit ? 'delegation' THEN
            SELECT chk.* INTO STRICT grant_result FROM writ_ledger.check_session_transition_grant(
                t,p,grant_label,request,fp,bundle,expected_binding,issued_at,audit->'delegation') chk;
        ELSE
            SELECT chk.* INTO STRICT grant_result FROM writ_ledger.check_ordinary_m4_grant(
                t,p,grant_label,request,fp,bundle,expected_binding,issued_at) chk;
        END IF;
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
    INSERT INTO writ_ledger.promotion_receipt VALUES(t,p,k,w,head.revision+1,fp,rec,policy.revision,audit,evidence||jsonb_build_object('consumed',ids,'signed',checked_signoffs),seal,material,e,session_user);
    IF NOT FOUND THEN RAISE EXCEPTION 'receipt missing'; END IF;
    INSERT INTO writ_ledger.signoff_use SELECT c.signoff,c.id,rec,sha256(convert_to(to_jsonb(c)::text,'UTF8'))
        FROM writ_ledger.signoff_challenge c
        WHERE (c.tenant,c.project,c.status)=(t,p,'consumed') AND c.signoff=ANY(checked_signoffs);
    IF (SELECT count(*) FROM writ_ledger.signoff_use u WHERE u.record_id=rec)<>cardinality(checked_signoffs)
        THEN RAISE EXCEPTION 'signoff consumption incomplete'; END IF;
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
        WHEN 'promotion_quorum_attempt_once' THEN outcome:='record_replayed';
        WHEN 'promotion_attestation_pkey' THEN outcome:='attestation_replayed';
        ELSE RAISE;
    END CASE;
    epoch:=e; RETURN NEXT;
END;
$$;
COMMIT;
