-- Coordinator receiver. Provision a different authenticated sink identity for each protected scope.
BEGIN;
CREATE TABLE writ_ledger.takeover_sink (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    sink_id text COLLATE "C" NOT NULL CHECK (sink_id<>''), sink_login regrole NOT NULL,
    PRIMARY KEY(tenant,project),
    FOREIGN KEY(tenant,project,sink_login) REFERENCES writ_ledger.scope_role
);
CREATE TABLE writ_ledger.sink_drain (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    source_digest text NOT NULL, staged_digest text NOT NULL, predecessor bigint NOT NULL,
    successor bigint NOT NULL CHECK (successor=predecessor+1), operation uuid NOT NULL,
    sink_id text COLLATE "C" NOT NULL, sink_login regrole NOT NULL, requested_by name NOT NULL,
    sink_receipt uuid, outcome_digest text CHECK (outcome_digest ~ '^sha256:[0-9a-f]{64}$'),
    PRIMARY KEY(tenant,project,predecessor), UNIQUE(tenant,project,operation), UNIQUE(sink_id,sink_receipt),
    CHECK ((sink_receipt IS NULL)=(outcome_digest IS NULL))
);

CREATE FUNCTION writ_ledger.request_sink_drain(t text,p text,s text,g text,e bigint,op uuid)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE sink writ_ledger.takeover_sink; result text;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' OR e IS NULL OR op IS NULL
       OR writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e THEN RETURN NULL; END IF;
    SELECT v.* INTO sink FROM writ_ledger.takeover_sink v WHERE v.tenant=t AND v.project=p FOR SHARE;
    IF NOT FOUND OR sink.sink_login=session_user::regrole OR NOT EXISTS (SELECT FROM writ_ledger.takeover_role a
        WHERE a.tenant=t AND a.project=p AND a.login_role=session_user::regrole) THEN RETURN NULL; END IF;
    INSERT INTO writ_ledger.sink_drain(tenant,project,source_digest,staged_digest,predecessor,successor,operation,
        sink_id,sink_login,requested_by) VALUES(t,p,s,g,e,e+1,op,sink.sink_id,sink.sink_login,session_user)
        ON CONFLICT DO NOTHING;
    SELECT d.sink_id INTO result FROM writ_ledger.sink_drain d WHERE
      (d.tenant,d.project,d.source_digest,d.staged_digest,d.predecessor,d.operation,d.sink_id,d.sink_login)
       =(t,p,s,g,e,op,sink.sink_id,sink.sink_login);
    RETURN result;
END;
$$;

-- Only the separate sink can submit a receipt for its own durable predecessor drain.
CREATE FUNCTION writ_ledger.acknowledge_sink_drain(t text,p text,s text,g text,e bigint,op uuid,
    sink_identity text,receipt uuid,outcomes text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE current_epoch bigint; prior writ_ledger.sink_drain;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' OR receipt IS NULL OR outcomes IS NULL
        OR outcomes !~ '^sha256:[0-9a-f]{64}$' THEN RETURN false; END IF;
    current_epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF current_epoch IS NULL OR e IS NULL OR current_epoch<e THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT FROM writ_ledger.takeover_sink v WHERE v.tenant=t AND v.project=p
        AND v.sink_login=session_user::regrole AND v.sink_id=sink_identity) OR EXISTS (
        SELECT FROM writ_ledger.takeover_role a WHERE a.tenant=t AND a.project=p AND a.login_role=session_user::regrole)
        THEN RETURN false; END IF;
    SELECT d.* INTO prior FROM writ_ledger.sink_drain d WHERE (d.tenant,d.project,d.source_digest,d.staged_digest,
        d.predecessor,d.operation,d.sink_id,d.sink_login)=(t,p,s,g,e,op,sink_identity,session_user::regrole);
    IF NOT FOUND THEN RETURN false; END IF;
    IF prior.sink_receipt IS NOT NULL THEN RETURN (prior.sink_receipt,prior.outcome_digest)=(receipt,outcomes); END IF;
    IF current_epoch<>e THEN RETURN false; END IF;
    UPDATE writ_ledger.sink_drain SET sink_receipt=receipt,outcome_digest=outcomes
      WHERE tenant=t AND project=p AND predecessor=e;
    RETURN FOUND;
END;
$$;
CREATE FUNCTION writ_ledger.require_sink_drain() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE sink writ_ledger.takeover_sink;
BEGIN
    SELECT v.* INTO sink FROM writ_ledger.takeover_sink v WHERE v.tenant=NEW.tenant AND v.project=NEW.project FOR SHARE;
    IF FOUND AND NOT EXISTS (SELECT FROM writ_ledger.sink_drain d WHERE
        (d.tenant,d.project,d.source_digest,d.staged_digest,d.predecessor,d.successor,d.operation,d.sink_id,d.sink_login)=
        (NEW.tenant,NEW.project,NEW.source_digest,NEW.staged_digest,NEW.predecessor_epoch,NEW.successor_epoch,
        NEW.operation_id,sink.sink_id,sink.sink_login) AND d.sink_receipt IS NOT NULL) THEN
        RAISE EXCEPTION 'configured sink drain required' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER require_sink_drain BEFORE INSERT ON writ_migration.fence_receipt
 FOR EACH ROW EXECUTE FUNCTION writ_ledger.require_sink_drain();
REVOKE ALL ON FUNCTION writ_ledger.request_sink_drain(text,text,text,text,bigint,uuid),
 writ_ledger.acknowledge_sink_drain(text,text,text,text,bigint,uuid,text,uuid,text),
 writ_ledger.require_sink_drain() FROM PUBLIC;
COMMIT;
