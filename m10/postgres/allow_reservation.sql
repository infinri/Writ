-- Live use-time authorization, independent of historic migration streams.
BEGIN;
CREATE TABLE writ_ledger.authorization_custodian (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, login_role regrole NOT NULL,
    PRIMARY KEY (tenant,project,login_role),
    FOREIGN KEY (tenant,project,login_role) REFERENCES writ_ledger.scope_role (tenant,project,login_role)
);
CREATE TABLE writ_ledger.authorization_revision (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0), bundle_sha text CHECK (bundle_sha ~ '^sha256:[0-9a-f]{64}$'),
    epoch bigint NOT NULL, recorded_by name NOT NULL,
    PRIMARY KEY (tenant,project,revision),
    FOREIGN KEY (tenant,project) REFERENCES writ_migration.writer_admission (tenant,project)
);
CREATE TABLE writ_ledger.allow_reservation_event (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    idempotency_key text COLLATE "C" NOT NULL, authorization_revision bigint NOT NULL,
    acceptance_revision bigint NOT NULL, seal_key text NOT NULL, seal_material text NOT NULL,
    kind text NOT NULL, epoch bigint NOT NULL, recorded_by name NOT NULL,
    PRIMARY KEY (tenant,idempotency_key,authorization_revision,acceptance_revision,epoch,seal_key,seal_material),
    FOREIGN KEY (tenant,idempotency_key) REFERENCES writ_ledger.execution_receipt (tenant,idempotency_key),
    FOREIGN KEY (tenant,project,authorization_revision) REFERENCES writ_ledger.authorization_revision,
    FOREIGN KEY (tenant,project,acceptance_revision) REFERENCES writ_ledger.acceptance_policy_revision
);
CREATE FUNCTION writ_ledger.publish_authorization(
    t text,p text,s text,g text,e bigint,expected bigint,bundle text
) RETURNS TABLE (epoch bigint,revision bigint,committed boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE prior writ_ledger.authorization_revision;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'authorization requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch = e THEN
        PERFORM FROM writ_ledger.authorization_custodian c WHERE c.tenant=t AND c.project=p AND
            c.login_role::oid=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=session_user) FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'authorization custodian required' USING ERRCODE='42501'; END IF;
        SELECT r.* INTO prior FROM writ_ledger.authorization_revision r
            WHERE r.tenant=t AND r.project=p ORDER BY r.revision DESC LIMIT 1;
        revision := coalesce(prior.revision,0);
        IF revision = expected + 1 AND prior.bundle_sha IS NOT DISTINCT FROM bundle AND prior.recorded_by=session_user THEN
            committed := false;
        ELSIF revision = expected THEN
            revision := revision + 1;
            INSERT INTO writ_ledger.authorization_revision VALUES (t,p,revision,bundle,e,session_user);
            IF NOT FOUND THEN RAISE EXCEPTION 'authorization publication did not persist'; END IF;
            committed := true;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;
CREATE FUNCTION writ_ledger.reserve_allowed(
    t text,p text,s text,g text,e bigint,seal text,material text,k text,fp text,kind text,bundle text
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
       OR acceptance.prerequisites ? kind THEN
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
REVOKE ALL ON FUNCTION writ_ledger.publish_authorization(text,text,text,text,bigint,bigint,text),
    writ_ledger.reserve_allowed(text,text,text,text,bigint,text,text,text,text,text,text) FROM PUBLIC;
COMMIT;
