-- Preserve the issuing epoch of each future actual dispatch, also when the receipt later changes status.
BEGIN;
CREATE TABLE writ_ledger.sink_dispatch (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, idempotency_key text COLLATE "C" NOT NULL,
    fingerprint text NOT NULL, permit bigint NOT NULL UNIQUE CHECK(permit>0), epoch bigint NOT NULL,
    source_digest text NOT NULL, staged_digest text NOT NULL, sink_id text NOT NULL, sink_login regrole NOT NULL,
    PRIMARY KEY(tenant,idempotency_key),
    FOREIGN KEY(tenant,idempotency_key) REFERENCES writ_ledger.execution_receipt
);
CREATE FUNCTION writ_ledger.capture_sink_dispatch() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE target writ_ledger.takeover_sink; a writ_migration.writer_admission;
BEGIN
    SELECT v.* INTO target FROM writ_ledger.takeover_sink v WHERE (v.tenant,v.project)=(NEW.tenant,NEW.project) FOR SHARE;
    IF NOT FOUND THEN RETURN NEW; END IF;
    SELECT v.* INTO STRICT a FROM writ_migration.writer_admission v WHERE (v.tenant,v.project)=(NEW.tenant,NEW.project) FOR UPDATE;
    IF a.admitted_epoch IS NULL OR EXISTS(SELECT FROM writ_ledger.sink_drain d WHERE
        (d.tenant,d.project,d.predecessor)=(NEW.tenant,NEW.project,a.epoch)) THEN
        RAISE EXCEPTION 'dispatch refused for draining or unadmitted scope' USING ERRCODE='23514';
    END IF;
    INSERT INTO writ_ledger.sink_dispatch VALUES(NEW.tenant,NEW.project,NEW.idempotency_key,NEW.fingerprint,
        NEW.permit,a.epoch,a.source_digest,a.staged_digest,target.sink_id,target.sink_login);
    RETURN NEW;
END;
$$;
CREATE TRIGGER capture_sink_dispatch AFTER UPDATE OF status ON writ_ledger.execution_receipt
    FOR EACH ROW WHEN (OLD.status='reserved' AND NEW.status='dispatched') EXECUTE FUNCTION writ_ledger.capture_sink_dispatch();

CREATE FUNCTION writ_ledger.read_sink_dispatch(t text,p text,s text,g text,e bigint,k text,fp text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result bigint;
BEGIN
    IF e IS NULL OR writ_ledger.current_epoch(t,p,s,g,false) IS DISTINCT FROM e THEN RETURN NULL; END IF;
    SELECT d.permit INTO result FROM writ_ledger.sink_dispatch d
      JOIN writ_ledger.takeover_sink v USING(tenant,project,sink_id,sink_login)
      JOIN writ_ledger.execution_receipt r USING(tenant,project,idempotency_key,fingerprint,permit)
      WHERE (d.tenant,d.project,d.epoch,d.source_digest,d.staged_digest,d.sink_login,d.idempotency_key,d.fingerprint)
        =(t,p,e,s,g,session_user::regrole,k,fp) AND r.status='dispatched';
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.capture_sink_dispatch(),writ_ledger.read_sink_dispatch(text,text,text,text,bigint,text,text) FROM PUBLIC;
CREATE FUNCTION writ_ledger.read_sink_successor(t text,p text,s text,g text,e bigint,op uuid)
RETURNS TABLE(sink_identity text,receipt_id uuid,outcomes text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE current_epoch bigint;
BEGIN
    current_epoch:=writ_ledger.current_epoch(t,p,s,g,false);
    IF current_epoch IS NULL OR e IS NULL OR current_epoch<>e+1 THEN RETURN; END IF;
    RETURN QUERY SELECT d.sink_id,d.sink_receipt,d.outcome_digest FROM writ_ledger.sink_drain d
        JOIN writ_ledger.takeover_sink v USING(tenant,project,sink_id,sink_login)
        JOIN writ_migration.fence_receipt f ON (f.tenant,f.project,f.operation_id,f.source_digest,f.staged_digest,
            f.predecessor_epoch,f.successor_epoch)=(d.tenant,d.project,d.operation,d.source_digest,d.staged_digest,
            d.predecessor,d.successor)
        JOIN writ_ledger.takeover_account a ON (a.tenant,a.project,a.operation_id)=(f.tenant,f.project,f.operation_id)
        WHERE (d.tenant,d.project,d.predecessor,d.operation,d.source_digest,d.staged_digest,d.sink_login)=
            (t,p,e,op,s,g,session_user::regrole) AND d.sink_receipt IS NOT NULL;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.read_sink_successor(text,text,text,text,bigint,uuid) FROM PUBLIC;
-- The independent dispatch bridge binds the destination as well as the durable issuing epoch.
CREATE FUNCTION writ_ledger.dispatch_for_sink(t text,p text,s text,g text,e bigint,k text,fp text,sink text)
RETURNS bigint LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT writ_ledger.read_sink_dispatch(t,p,s,g,e,k,fp)
    FROM writ_ledger.takeover_sink v WHERE (v.tenant,v.project,v.sink_login,v.sink_id)=(t,p,session_user::regrole,sink)
$$;
REVOKE ALL ON FUNCTION writ_ledger.dispatch_for_sink(text,text,text,text,bigint,text,text,text) FROM PUBLIC;
COMMIT;
