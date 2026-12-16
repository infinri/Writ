-- Install after allow_dispatch and m4_grant_use. No historic import writes live state.
BEGIN;
CREATE TABLE writ_ledger.workflow_custodian (
    tenant text COLLATE "C", project text COLLATE "C", login_role regrole,
    PRIMARY KEY (tenant, project, login_role),
    FOREIGN KEY (tenant, project, login_role) REFERENCES writ_ledger.scope_role
);
CREATE TABLE writ_ledger.workflow_protection (
    tenant text COLLATE "C", project text COLLATE "C", authorization_revision bigint,
    protected_states text[] NOT NULL, protected_edges jsonb NOT NULL,
    PRIMARY KEY (tenant,project,authorization_revision),
    FOREIGN KEY (tenant,project,authorization_revision) REFERENCES writ_ledger.authorization_revision
);
CREATE FUNCTION writ_ledger.bind_workflow_protection(t text,p text,s text,g text,e bigint,
    revision bigint,bundle text,states text[],edges text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE current_head writ_ledger.authorization_revision;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RAISE EXCEPTION 'current policy required'; END IF;
    IF writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e OR e IS NULL THEN RETURN false; END IF;
    PERFORM FROM writ_ledger.authorization_custodian c WHERE (c.tenant,c.project,c.login_role)=(t,p,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'authorization custodian required' USING ERRCODE='42501'; END IF;
    SELECT a.* INTO current_head FROM writ_ledger.authorization_revision a
        WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
    IF bundle IS NULL OR (current_head.revision,current_head.bundle_sha) IS DISTINCT FROM (revision,bundle) THEN RETURN false; END IF;
    INSERT INTO writ_ledger.workflow_protection VALUES(t,p,revision,states,edges::jsonb) ON CONFLICT DO NOTHING;
    RETURN EXISTS(SELECT FROM writ_ledger.workflow_protection x WHERE
        (x.tenant,x.project,x.authorization_revision,x.protected_states,x.protected_edges)=(t,p,revision,states,edges::jsonb));
END;
$$;
CREATE TABLE writ_ledger.workflow_revision (
    tenant text COLLATE "C", project text COLLATE "C", workflow text COLLATE "C",
    revision bigint CHECK (revision BETWEEN 0 AND 9007199254740991),
    task text NOT NULL, state text NOT NULL, snapshot text NOT NULL,
    digest text NOT NULL CHECK (digest ~ '^sha256:[0-9a-f]{64}$'),
    authorization_revision bigint NOT NULL,
    operator_id text NOT NULL, issuer text NOT NULL, channel text NOT NULL,
    evidence_ref text NOT NULL, issued_at text NOT NULL, epoch bigint NOT NULL, recorded_by name NOT NULL,
    PRIMARY KEY (tenant,project,workflow,revision),
    FOREIGN KEY (tenant,project,authorization_revision) REFERENCES writ_ledger.authorization_revision
);
CREATE FUNCTION writ_ledger.administer_workflow(t text,p text,s text,g text,e bigint,w text,
    task_id text,initial_state text,snapshot_id text,artifact_digest text,bundle text,
    operator_id text,issuer text,channel text,evidence_ref text,issued_at text)
RETURNS TABLE(epoch bigint,outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE prior writ_ledger.workflow_revision; auth writ_ledger.authorization_revision;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'workflow requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    PERFORM FROM writ_ledger.workflow_custodian c WHERE (c.tenant,c.project,c.login_role)=(t,p,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'workflow custodian required' USING ERRCODE='42501'; END IF;
    SELECT a.* INTO auth FROM writ_ledger.authorization_revision a WHERE (a.tenant,a.project)=(t,p)
        ORDER BY a.revision DESC LIMIT 1;
    IF auth.bundle_sha IS NULL OR auth.bundle_sha IS DISTINCT FROM bundle THEN outcome:='policy'; RETURN NEXT; RETURN; END IF;
    IF task_id IS NOT NULL AND NOT EXISTS (SELECT FROM writ_ledger.workflow_protection x WHERE
        (x.tenant,x.project,x.authorization_revision)=(t,p,auth.revision) AND NOT initial_state=ANY(x.protected_states)
        AND NOT EXISTS(SELECT FROM jsonb_array_elements(x.protected_edges) z(edge) WHERE z.edge->>'to_state'=initial_state))
    THEN outcome:='protected'; RETURN NEXT; RETURN; END IF;
    SELECT r.* INTO prior FROM writ_ledger.workflow_revision r WHERE (r.tenant,r.project,r.workflow)=(t,p,w)
        ORDER BY r.revision DESC LIMIT 1;
    IF (task_id IS NULL) <> (initial_state IS NULL) THEN RAISE EXCEPTION 'invalid workflow operation'; END IF;
    IF task_id IS NOT NULL AND FOUND THEN outcome:='exists'; RETURN NEXT; RETURN; END IF;
    IF task_id IS NULL AND prior.revision IS NULL THEN outcome:='unknown'; RETURN NEXT; RETURN; END IF;
    INSERT INTO writ_ledger.workflow_revision VALUES (t,p,w,coalesce(prior.revision+1,0),
        coalesce(prior.task,task_id),coalesce(prior.state,initial_state),snapshot_id,artifact_digest,
        auth.revision,operator_id,issuer,channel,evidence_ref,issued_at,e,session_user);
    IF NOT FOUND THEN RAISE EXCEPTION 'workflow revision did not persist'; END IF;
    outcome:='committed'; RETURN NEXT;
END;
$$;
CREATE FUNCTION writ_ledger.read_workflow(t text,p text,s text,g text,e bigint,w text)
RETURNS TABLE(epoch bigint,revision bigint,task text,state text,snapshot text,digest text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'workflow requires current committed state';
    END IF;
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch=e THEN
        SELECT r.revision,r.task,r.state,r.snapshot,r.digest INTO revision,task,state,snapshot,digest
            FROM writ_ledger.workflow_revision r WHERE (r.tenant,r.project,r.workflow)=(t,p,w)
            ORDER BY r.revision DESC LIMIT 1;
    END IF;
    RETURN NEXT;
END;
$$;
-- Record the workflow revision for a guarded grantless reservation in the transaction
-- creating it. A direct invocation of the old dispatch function must obey the same fence.
CREATE TABLE writ_ledger.workflow_reservation (
    tenant text COLLATE "C", project text COLLATE "C", idempotency_key text COLLATE "C",
    workflow text COLLATE "C" NOT NULL, revision bigint NOT NULL,
    PRIMARY KEY (tenant,idempotency_key),
    FOREIGN KEY (tenant,idempotency_key) REFERENCES writ_ledger.execution_receipt,
    FOREIGN KEY (tenant,project,workflow,revision) REFERENCES writ_ledger.workflow_revision
);
CREATE FUNCTION writ_ledger.action_workflow(t text,p text,request jsonb)
RETURNS text LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $$
DECLARE named text; target text; w text;
BEGIN
    named:=request #>> '{action,attributes,workflow_id}';
    target:=request #>> '{action,resource,canonical_resource_id}';
    IF target LIKE 'workflow:%' THEN
        w:=substr(target,length('workflow:'||t||'/'||p||'/')+1);
        IF target <> 'workflow:'||t||'/'||p||'/'||w OR named IS NOT NULL AND named<>w THEN
            RAISE EXCEPTION 'workflow scope mismatch';
        END IF;
    ELSE w:=named; END IF;
    RETURN w;
END;
$$;
CREATE FUNCTION writ_ledger.reserve_sealed_allow(t text,p text,s text,g text,e bigint,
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
    SELECT * INTO STRICT result FROM writ_ledger.reserve_allowed(t,p,s,g,e,seal,material,k,
        'sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex'),request #>> '{action,kind}',bundle);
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
CREATE FUNCTION writ_ledger.dispatch_sealed_allow(t text,p text,s text,g text,e bigint,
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
    RETURN QUERY SELECT r.* FROM writ_ledger.dispatch_reserved_allow(t,p,s,g,e,seal,material,k,
        'sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex'),request #>> '{action,kind}',bundle) r;
END;
$$;
CREATE FUNCTION writ_ledger.fence_workflow_dispatch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE bound writ_ledger.workflow_reservation; head bigint;
BEGIN
    SELECT b.* INTO bound FROM writ_ledger.workflow_reservation b WHERE (b.tenant,b.idempotency_key)=(NEW.tenant,NEW.idempotency_key);
    IF FOUND THEN
        SELECT max(r.revision) INTO head FROM writ_ledger.workflow_revision r WHERE
            (r.tenant,r.project,r.workflow)=(bound.tenant,bound.project,bound.workflow);
        IF head IS DISTINCT FROM bound.revision THEN RAISE EXCEPTION 'workflow revision changed'; END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER fence_workflow_dispatch BEFORE UPDATE OF status ON writ_ledger.execution_receipt
    FOR EACH ROW WHEN (NEW.status='dispatched') EXECUTE FUNCTION writ_ledger.fence_workflow_dispatch();
REVOKE ALL ON FUNCTION writ_ledger.administer_workflow(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text),
    writ_ledger.bind_workflow_protection(text,text,text,text,bigint,bigint,text,text[],text),
    writ_ledger.read_workflow(text,text,text,text,bigint,text),
    writ_ledger.reserve_sealed_allow(text,text,text,text,bigint,text,text,text,text,text,bigint),
    writ_ledger.dispatch_sealed_allow(text,text,text,text,bigint,text,text,text,text,text,bigint),
    writ_ledger.action_workflow(text,text,jsonb), writ_ledger.fence_workflow_dispatch() FROM PUBLIC;
-- Fingerprint-only reservations cannot identify a workflow. Retire direct
-- grants at upgrade. The scoped wrapper still calls the helper as its owner.
DO $$
DECLARE old_function regprocedure; grantee_name name;
BEGIN
    FOR old_function,grantee_name IN SELECT DISTINCT f.oid::regprocedure,r.rolname FROM pg_proc f
        CROSS JOIN LATERAL aclexplode(f.proacl) a JOIN pg_roles r ON r.oid=a.grantee
        WHERE f.oid IN ('writ_ledger.reserve_allowed(text,text,text,text,bigint,text,text,text,text,text,text)'::regprocedure,
            'writ_ledger.dispatch_reserved_allow(text,text,text,text,bigint,text,text,text,text,text,text)'::regprocedure)
            AND r.oid<>f.proowner AND a.privilege_type='EXECUTE'
    LOOP
        EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM %I CASCADE',old_function,grantee_name);
    END LOOP;
END;
$$;
COMMIT;
