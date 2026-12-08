-- Install on the separately controlled transactional effect database. This schema grants no effect authority.
BEGIN;
CREATE SCHEMA writ_effect_sink;
REVOKE ALL ON SCHEMA writ_effect_sink FROM PUBLIC;
CREATE TABLE writ_effect_sink.epoch_adapter (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, epoch bigint NOT NULL CHECK(epoch>0),
    adapter regrole NOT NULL, PRIMARY KEY(tenant,project,epoch), UNIQUE(tenant,project,adapter),
    UNIQUE(tenant,project,epoch,adapter)
);
CREATE TABLE writ_effect_sink.scope (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, sink_id text NOT NULL,
    source_digest text NOT NULL CHECK(source_digest ~ '^[0-9a-f]{64}$'),
    staged_digest text NOT NULL CHECK(staged_digest ~ '^[0-9a-f]{64}$'),
    epoch bigint NOT NULL CHECK(epoch>0), accepting boolean NOT NULL,
    adapter regrole NOT NULL, controller regrole NOT NULL CHECK(adapter<>controller),
    coordinator regrole NOT NULL CHECK(coordinator<>controller AND coordinator<>adapter),
    FOREIGN KEY(tenant,project,epoch,adapter) REFERENCES writ_effect_sink.epoch_adapter(tenant,project,epoch,adapter),
    PRIMARY KEY (tenant,project)
);
CREATE TABLE writ_effect_sink.dispatch_binding (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, epoch bigint NOT NULL,
    permit bigint NOT NULL CHECK(permit>0), fingerprint text NOT NULL CHECK(fingerprint ~ '^sha256:[0-9a-f]{64}$'),
    idempotency_key text COLLATE "C" NOT NULL CHECK(idempotency_key<>''), PRIMARY KEY(tenant,permit),
    UNIQUE(tenant,idempotency_key), FOREIGN KEY(tenant,project,epoch) REFERENCES writ_effect_sink.epoch_adapter
);
CREATE TABLE writ_effect_sink.permit (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, epoch bigint NOT NULL,
    permit bigint NOT NULL CHECK(permit>0), fingerprint text NOT NULL CHECK(fingerprint ~ '^sha256:[0-9a-f]{64}$'),
    idempotency_key text COLLATE "C" NOT NULL CHECK(idempotency_key<>''), outcome text CHECK(outcome IN ('applied','failed')),
    PRIMARY KEY(tenant,permit), UNIQUE(tenant,idempotency_key),
    FOREIGN KEY(tenant,project) REFERENCES writ_effect_sink.scope
);
CREATE TABLE writ_effect_sink.drain (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, predecessor bigint NOT NULL,
    source_digest text NOT NULL, staged_digest text NOT NULL, operation uuid NOT NULL,
    sink_id text NOT NULL, receipt uuid UNIQUE, outcome_digest text,
    PRIMARY KEY(tenant,project,predecessor), UNIQUE(tenant,project,operation),
    CHECK((receipt IS NULL)=(outcome_digest IS NULL))
);
-- A separately authenticated target bridge reads the original committed dispatch (including its issuing
-- epoch) before registering its exact identity. A worker cannot register its own permit.
CREATE FUNCTION writ_effect_sink.register_dispatch(t text,p text,s text,g text,e bigint,num bigint,k text,fp text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM FROM writ_effect_sink.scope v WHERE (v.tenant,v.project,v.source_digest,v.staged_digest,v.epoch,v.coordinator)
        =(t,p,s,g,e,session_user::regrole) AND v.accepting FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO writ_effect_sink.dispatch_binding VALUES (t,p,e,num,fp,k) ON CONFLICT DO NOTHING;
    RETURN FOUND OR EXISTS(SELECT FROM writ_effect_sink.dispatch_binding v WHERE
        (v.tenant,v.project,v.epoch,v.permit,v.fingerprint,v.idempotency_key)=(t,p,e,num,fp,k));
END;
$$;
-- The installed adapter has already verified the individual J-3 permit and its independently authenticated
-- epoch binding. Only a newly accepted claim permits the adapter to start its already authorized effect.
CREATE FUNCTION writ_effect_sink.claim(t text,p text,s text,g text,e bigint,num bigint,k text,fp text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM FROM writ_effect_sink.scope v WHERE (v.tenant,v.project,v.source_digest,v.staged_digest,v.epoch,v.adapter)
        =(t,p,s,g,e,session_user::regrole) AND v.accepting FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF NOT EXISTS(SELECT FROM writ_effect_sink.dispatch_binding d WHERE
        (d.tenant,d.project,d.epoch,d.permit,d.idempotency_key,d.fingerprint)=(t,p,e,num,k,fp)) THEN RETURN false; END IF;
    INSERT INTO writ_effect_sink.permit(tenant,project,epoch,permit,idempotency_key,fingerprint)
        VALUES(t,p,e,num,k,fp) ON CONFLICT DO NOTHING;
    RETURN FOUND;
END;
$$;
-- Commit in the same local transaction as the adapter's irreversible effect, or after its independent
-- durable store established the exact outcome. Connection loss leaves an unresolved claim blocking drain.
CREATE FUNCTION writ_effect_sink.settle(t text,p text,s text,g text,e bigint,num bigint,k text,fp text,result text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF result IS NULL OR result NOT IN ('applied','failed') THEN RETURN false; END IF;
    PERFORM FROM writ_effect_sink.scope v WHERE (v.tenant,v.project,v.source_digest,v.staged_digest,v.epoch,v.adapter)
        =(t,p,s,g,e,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE writ_effect_sink.permit v SET outcome=result WHERE (v.tenant,v.project,v.epoch,v.permit,v.fingerprint,v.idempotency_key)
        =(t,p,e,num,fp,k) AND v.outcome IS NULL;
    RETURN FOUND OR EXISTS(SELECT FROM writ_effect_sink.permit v WHERE
        (v.tenant,v.project,v.epoch,v.permit,v.fingerprint,v.idempotency_key,v.outcome)=(t,p,e,num,fp,k,result));
END;
$$;

CREATE FUNCTION writ_effect_sink.drain_predecessor(t text,p text,s text,g text,e bigint,op uuid)
RETURNS TABLE(sink_identity text,receipt_id uuid,outcomes text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE scope writ_effect_sink.scope; saved writ_effect_sink.drain; entry record; chain bytea;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' OR op IS NULL THEN RETURN; END IF;
    SELECT v.* INTO scope FROM writ_effect_sink.scope v WHERE
      (v.tenant,v.project,v.source_digest,v.staged_digest,v.controller)=(t,p,s,g,session_user::regrole) FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;
    SELECT d.* INTO saved FROM writ_effect_sink.drain d WHERE (d.tenant,d.project,d.predecessor)=(t,p,e);
    IF FOUND THEN
        IF (saved.operation,saved.source_digest,saved.staged_digest,saved.sink_id) IS DISTINCT FROM
            (op,s,g,scope.sink_id) THEN RETURN; END IF;
        IF saved.receipt IS NOT NULL THEN
            RETURN QUERY SELECT saved.sink_id,saved.receipt,saved.outcome_digest;
            RETURN;
        END IF;
    ELSE
        IF scope.epoch<>e OR NOT scope.accepting THEN RETURN; END IF;
        INSERT INTO writ_effect_sink.drain(tenant,project,predecessor,source_digest,staged_digest,operation,sink_id)
            VALUES(t,p,e,s,g,op,scope.sink_id);
        UPDATE writ_effect_sink.scope SET accepting=false WHERE tenant=t AND project=p;
    END IF;
    IF EXISTS (SELECT FROM writ_effect_sink.permit v WHERE (v.tenant,v.project)=(t,p) AND v.outcome IS NULL) THEN
        RETURN QUERY SELECT scope.sink_id,NULL::uuid,NULL::text;
        RETURN;
    END IF;
    chain:=sha256(convert_to(jsonb_build_array('writ-sink-drain/1',scope.sink_id,t,p,s,g,e,e+1,op)::text,'UTF8'));
    FOR entry IN SELECT v.permit,v.idempotency_key,v.fingerprint,v.outcome FROM writ_effect_sink.permit v
        WHERE (v.tenant,v.project,v.epoch)=(t,p,e) ORDER BY v.permit LOOP
        chain:=sha256(chain || sha256(convert_to(jsonb_build_array(entry.permit,entry.idempotency_key,
            entry.fingerprint,entry.outcome)::text,'UTF8')));
    END LOOP;
    RETURN QUERY UPDATE writ_effect_sink.drain d SET receipt=gen_random_uuid(),outcome_digest='sha256:'||encode(chain,'hex')
      WHERE (d.tenant,d.project,d.predecessor)=(t,p,e) RETURNING d.sink_id,d.receipt,d.outcome_digest;
END;
$$;
-- This bridge already verified the coordinator's committed accounted fence receipt.
CREATE FUNCTION writ_effect_sink.activate_successor(t text,p text,s text,g text,e bigint,op uuid,ack uuid,hash text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE scope writ_effect_sink.scope; successor regrole;
BEGIN
    SELECT v.* INTO scope FROM writ_effect_sink.scope v WHERE
      (v.tenant,v.project,v.source_digest,v.staged_digest,v.coordinator)=(t,p,s,g,session_user::regrole) FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS(SELECT FROM writ_effect_sink.drain d
        WHERE (d.tenant,d.project,d.source_digest,d.staged_digest,d.predecessor,d.sink_id,d.operation,d.receipt,d.outcome_digest)
            =(t,p,s,g,e,scope.sink_id,op,ack,hash)) THEN RETURN false; END IF;
    IF scope.epoch=e+1 THEN RETURN true; END IF;
    IF scope.epoch<>e OR scope.accepting THEN RETURN false; END IF;
    SELECT a.adapter INTO successor FROM writ_effect_sink.epoch_adapter a WHERE (a.tenant,a.project,a.epoch)=(t,p,e+1);
    IF NOT FOUND OR successor IN(scope.controller,scope.coordinator) THEN RETURN false; END IF;
    UPDATE writ_effect_sink.scope SET epoch=e+1,accepting=true,adapter=successor WHERE tenant=t AND project=p;
    RETURN FOUND;
END;
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA writ_effect_sink FROM PUBLIC;
-- Destination scope and the independently provisioned logical sink must both agree with the source.
CREATE FUNCTION writ_effect_sink.register_bound_dispatch(t text,p text,s text,g text,e bigint,num bigint,k text,fp text,sink text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM FROM writ_effect_sink.scope v WHERE (v.tenant,v.project,v.sink_id,v.coordinator)=(t,p,sink,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    RETURN writ_effect_sink.register_dispatch(t,p,s,g,e,num,k,fp);
END;
$$;
REVOKE ALL ON FUNCTION writ_effect_sink.register_bound_dispatch(text,text,text,text,bigint,bigint,text,text,text) FROM PUBLIC;
-- The current adapter may read its scope's durable outcomes across predecessor epochs for reconciliation.
-- One row with null fields means no recorded terminal outcome. No rows means unavailable scope.
CREATE FUNCTION writ_effect_sink.read_outcome(t text,p text,s text,g text,e bigint,sink text,num bigint)
RETURNS TABLE(idempotency_key text,fingerprint text,outcome text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT a.idempotency_key,a.fingerprint,a.outcome FROM writ_effect_sink.scope v
    LEFT JOIN writ_effect_sink.permit a ON (a.tenant,a.project,a.permit)=(v.tenant,v.project,num) AND a.outcome IS NOT NULL
    WHERE (v.tenant,v.project,v.source_digest,v.staged_digest,v.epoch,v.sink_id,v.adapter)
        =(t,p,s,g,e,sink,session_user::regrole)
$$;
REVOKE ALL ON FUNCTION writ_effect_sink.read_outcome(text,text,text,text,bigint,text,bigint) FROM PUBLIC;
CREATE FUNCTION writ_effect_sink.claim_bound(t text,p text,s text,g text,e bigint,num bigint,k text,fp text,sink text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM FROM writ_effect_sink.scope v WHERE (v.tenant,v.project,v.sink_id,v.adapter)=(t,p,sink,session_user::regrole) FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    RETURN writ_effect_sink.claim(t,p,s,g,e,num,k,fp);
END;
$$;
REVOKE ALL ON FUNCTION writ_effect_sink.claim_bound(text,text,text,text,bigint,bigint,text,text,text) FROM PUBLIC;
COMMIT;
