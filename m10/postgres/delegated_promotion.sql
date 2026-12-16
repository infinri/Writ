-- Owner-fenced M5b lifecycle prefix for a scoped PostgreSQL coordinator.
BEGIN;
CREATE TABLE writ_ledger.session_authority (
    tenant text COLLATE "C", project text COLLATE "C", binding jsonb NOT NULL,
    writer regrole NOT NULL, writer_key text NOT NULL, host_key text NOT NULL,
    revision bigint NOT NULL CHECK (revision BETWEEN 0 AND 4096), history text NOT NULL,
    PRIMARY KEY (tenant,project), FOREIGN KEY(tenant,project,writer) REFERENCES writ_ledger.scope_role,
    CHECK (binding->>'tenant'=tenant AND binding->>'project'=project
        AND binding->>'issuer'<>binding->>'realm' AND writer_key<>host_key),
    CHECK (history ~ '^sha256:[0-9a-f]{64}$')
);
CREATE TABLE writ_ledger.session_event (
    tenant text COLLATE "C", project text COLLATE "C", revision bigint CHECK (revision BETWEEN 1 AND 4096),
    event text NOT NULL CHECK (octet_length(event)<=8192), history text NOT NULL,
    PRIMARY KEY(tenant,project,revision), FOREIGN KEY(tenant,project) REFERENCES writ_ledger.session_authority
);
REVOKE ALL ON writ_ledger.session_authority,writ_ledger.session_event FROM PUBLIC;
CREATE TRIGGER session_authority_fence BEFORE INSERT OR UPDATE OR DELETE ON writ_ledger.session_authority
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_lock_authority_change();

CREATE FUNCTION writ_ledger.session_prefix(t text,p text,s text,g text,e bigint)
RETURNS TABLE(epoch bigint,binding text,writer_key text,host_key text,revision bigint,history text,events text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' THEN RAISE EXCEPTION 'current issuer required'; END IF;
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch=e THEN
        SELECT a.binding::text,a.writer_key,a.host_key,a.revision,a.history,
            ARRAY(SELECT v.event FROM writ_ledger.session_event v WHERE (v.tenant,v.project)=(t,p) ORDER BY v.revision)
            INTO binding,writer_key,host_key,revision,history,events FROM writ_ledger.session_authority a
            WHERE (a.tenant,a.project)=(t,p) AND (a.writer=session_user::regrole OR writ_ledger.m4_guard(t,p,s,g,e) OR EXISTS
                (SELECT FROM writ_ledger.promotion_broker b WHERE (b.tenant,b.project,b.login_role)=(t,p,session_user::regrole)))
            FOR SHARE OF a;
        IF cardinality(events) IS DISTINCT FROM revision::integer THEN RAISE EXCEPTION 'incomplete session prefix'; END IF;
    END IF;
    RETURN NEXT;
END;
$$;

-- A ceremony process may inspect only the two scoped lifecycle signing keys.
CREATE FUNCTION writ_ledger.session_signing_key(t text,p text,s text,g text,e bigint,id text,material text)
RETURNS TABLE(epoch bigint,seal_current boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    IF NOT EXISTS(SELECT FROM writ_ledger.session_authority a WHERE (a.tenant,a.project)=(t,p)
        AND id IN (a.writer_key,a.host_key) AND (a.writer=session_user::regrole OR writ_ledger.m4_guard(t,p,s,g,e)
            OR EXISTS(SELECT FROM writ_ledger.promotion_broker b WHERE (b.tenant,b.project,b.login_role)=(t,p,session_user::regrole)))
        FOR SHARE OF a) THEN RAISE EXCEPTION 'scoped session key unavailable'; END IF;
    SELECT k.seal_current INTO STRICT seal_current FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,id,material,NULL,NULL,NULL) k
        WHERE k.epoch=e;
    RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION writ_ledger.session_signing_key(text,text,text,text,bigint,text,text) FROM PUBLIC;

-- Only the admitted verifier for the separately signing lifecycle owner can advance
-- this journal. Session events grant no approval, signoff, or execution authority.
CREATE FUNCTION writ_ledger.append_session_head(t text,p text,s text,g text,e bigint,previous text,
    successor text,event_body text,issuer_key text,issuer_material text)
RETURNS TABLE(epoch bigint,advanced boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE a writ_ledger.session_authority; n bigint:=(event_body::jsonb->>'revision')::bigint;
BEGIN
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch=e THEN
        SELECT r.* INTO a FROM writ_ledger.session_authority r WHERE (r.tenant,r.project,r.writer)=(t,p,session_user::regrole) FOR UPDATE;
        advanced:=false;
        IF a.writer_key=issuer_key AND EXISTS (SELECT FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,issuer_key,issuer_material,NULL,NULL,NULL) k WHERE k.seal_current)
        THEN
            IF a.revision=n AND a.history=successor AND EXISTS (SELECT FROM writ_ledger.session_event v
                    WHERE (v.tenant,v.project,v.revision,v.event,v.history)=(t,p,n,event_body,successor)) THEN
                advanced:=true; RETURN NEXT; RETURN;
            END IF;
            IF a.revision+1<>n OR a.history<>previous OR n>4096 THEN RETURN NEXT; RETURN; END IF;
            INSERT INTO writ_ledger.session_event VALUES(t,p,n,event_body,successor);
            IF NOT FOUND THEN RAISE EXCEPTION 'missing session event'; END IF;
            UPDATE writ_ledger.session_authority SET revision=n,history=successor WHERE (tenant,project)=(t,p);
            IF NOT FOUND THEN RAISE EXCEPTION 'missing session head'; END IF;
            advanced:=true;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.session_prefix(text,text,text,text,bigint),
    writ_ledger.append_session_head(text,text,text,text,bigint,text,text,text,text,text) FROM PUBLIC;
-- One envelope per promotion. The seal-verifying broker replays the whole
-- prefix and verifies both signatures under this same transaction's fences.
CREATE FUNCTION writ_ledger.session_transition_action(t text,p text,s text,g text,e bigint,
    host_key text,host_material text,envelope jsonb,audit jsonb,label text)
RETURNS jsonb LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE issuer writ_ledger.session_authority; decision jsonb:=audit->'delegation';
    raw jsonb:=envelope->'action_request'; member jsonb; previous jsonb:='null'; live jsonb; observed jsonb;
    seen text[]:=ARRAY[]::text[];
BEGIN
    SELECT a.* INTO issuer FROM writ_ledger.session_authority a WHERE (a.tenant,a.project)=(t,p) FOR SHARE;
    IF envelope->>'contract' IS DISTINCT FROM 'writ-delegated-action/2' THEN
        IF decision IS NOT NULL OR (issuer.binding->>'realm')=envelope#>>'{principal,verified_by}' THEN
            RAISE EXCEPTION 'governed presenter required';
        END IF;
        RETURN envelope;
    END IF;
    IF issuer.binding IS NULL OR (envelope->'authority',issuer.host_key) IS DISTINCT FROM (issuer.binding,host_key)
        OR (decision->>'issuer_key',decision->>'history',(decision->>'revision')::bigint)
            IS DISTINCT FROM (issuer.writer_key,issuer.history,issuer.revision)
        OR (decision->>'head_seal_sha' ~ '^sha256:[0-9a-f]{64}$') IS DISTINCT FROM true
        OR (decision->>'request_seal_sha' ~ '^sha256:[0-9a-f]{64}$') IS DISTINCT FROM true
        OR (decision->>'issuer_material') IS NOT DISTINCT FROM host_material
        OR NOT EXISTS (SELECT FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,issuer.writer_key,
            decision->>'issuer_material',NULL,NULL,NULL) k WHERE k.seal_current)
        OR jsonb_typeof(envelope->'members') IS DISTINCT FROM 'array' OR jsonb_array_length(envelope->'members') NOT BETWEEN 1 AND 32
        THEN RAISE EXCEPTION 'invalid delegated promotion authority'; END IF;
    FOR member IN SELECT value FROM jsonb_array_elements(envelope->'members') LOOP
        SELECT v.event::jsonb INTO observed FROM writ_ledger.session_event v WHERE (v.tenant,v.project)=(t,p)
            AND coalesce(v.event::jsonb#>>'{member,session,id}',v.event::jsonb#>>'{member,id}')=member#>>'{session,id}'
            ORDER BY v.revision DESC LIMIT 1;
        IF NOT FOUND OR (observed->>'operation',observed->'member',member->'parent') IS DISTINCT FROM ('open'::text,member,previous)
            OR member#>>'{session,id}'=ANY(seen) THEN RAISE EXCEPTION 'session lineage changed'; END IF;
        seen:=array_append(seen,member#>>'{session,id}'); previous:=member->'session'; live:=member;
    END LOOP;
    IF (raw->>'tenant_id',raw->>'project_id',raw->>'agent_id',raw->>'session_id',raw#>>'{principal,id}',raw#>>'{principal,verified_by}',
        raw->>'parent_session_id',envelope->'session',envelope#>>'{principal,verified_by}')
        IS DISTINCT FROM (t,p,live->>'agent',live#>>'{session,id}',live->>'principal',issuer.binding->>'realm',live#>>'{parent,id}',previous,issuer.binding->>'realm')
        THEN RAISE EXCEPTION 'invalid delegated leaf'; END IF;
    RETURN raw;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.session_transition_action(text,text,text,text,bigint,text,text,jsonb,jsonb,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.commit_ordinary_transition(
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
    request:=writ_ledger.session_transition_action(t,p,s,g,e,seal,material,request,audit,grant_label);
    attrs:=request#>'{action,attributes}'; k:=request->>'idempotency_key'; src:=attrs->>'from_state'; dst:=attrs->>'to_state';
    w:=writ_ledger.action_workflow(t,p,request);
    IF w IS NULL OR src IS NULL OR dst IS NULL OR src=dst OR k IS NULL OR bundle IS NULL
        OR attrs IS DISTINCT FROM jsonb_build_object('from_state',src,'to_state',dst)
        OR request#>'{action,requested_capabilities}' IS DISTINCT FROM '[]'::jsonb
        OR (request->>'tenant_id',request->>'project_id',request#>>'{action,kind}',request#>>'{action,resource,canonical_resource_id}')
            IS DISTINCT FROM (t,p,'workflow.transition'::text,'workflow:'||t||'/'||p||'/'||w)
        OR (audit-'delegation') IS DISTINCT FROM jsonb_build_object('tenant',t,'project',p,'workflow',w,'fingerprint',fp,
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
        IF audit ? 'delegation' THEN
            SELECT chk.* INTO STRICT grant_result FROM writ_ledger.check_session_transition_grant(
                t,p,grant_label,request,fp,bundle,expected_binding,issued_at,audit->'delegation') chk;
        ELSE
            SELECT chk.* INTO STRICT grant_result FROM writ_ledger.check_ordinary_m4_grant(
                t,p,grant_label,request,fp,bundle,expected_binding,issued_at) chk;
        END IF;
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
