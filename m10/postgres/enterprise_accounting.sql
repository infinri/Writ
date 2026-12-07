-- Apply as the schema owner after ledger_foundation.sql. Provisioning a
-- tenant's quota is an explicit enterprise enrollment operation.
BEGIN;

CREATE TABLE writ_ledger.tenant_quota (
    tenant text COLLATE "C" PRIMARY KEY CHECK (tenant <> ''),
    quota_limit bigint NOT NULL CHECK (quota_limit > 0),
    outstanding bigint NOT NULL CHECK (outstanding BETWEEN 0 AND quota_limit)
);

CREATE TABLE writ_ledger.takeover_role (
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    login_role regrole NOT NULL,
    PRIMARY KEY (tenant, project, login_role),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);

CREATE TABLE writ_ledger.permit_allocator (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    next_permit bigint NOT NULL CHECK (next_permit >= 1)
);
INSERT INTO writ_ledger.permit_allocator (next_permit) VALUES (1);

CREATE TABLE writ_ledger.execution_receipt (
    tenant text COLLATE "C" NOT NULL REFERENCES writ_ledger.tenant_quota (tenant),
    project text COLLATE "C" NOT NULL,
    idempotency_key text COLLATE "C" NOT NULL CHECK (idempotency_key <> ''),
    fingerprint text COLLATE "C" NOT NULL CHECK (fingerprint ~ '^sha256:[0-9a-f]{64}$'),
    grant_label text COLLATE "C",
    status text COLLATE "C" NOT NULL CHECK (status IN (
        'reserved', 'dispatched', 'unknown_reconcile', 'observed_success', 'observed_failure'
    )),
    permit bigint UNIQUE CHECK (permit >= 1),
    outstanding_charge boolean GENERATED ALWAYS AS (
        status IN ('reserved', 'dispatched', 'unknown_reconcile')
    ) STORED,
    -- Historic observed or unknown receipts can predate durable permits.
    CHECK (status <> 'reserved' OR permit IS NULL),
    CHECK (status <> 'dispatched' OR permit IS NOT NULL),
    PRIMARY KEY (tenant, idempotency_key),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);
CREATE INDEX execution_receipt_live ON writ_ledger.execution_receipt (tenant, project)
    WHERE outstanding_charge;

-- Runtime transactions must lock admission then tenant quota before issuing
-- receipt DML. Keep the same locks for staging writes and charge only rows
-- actually changed, including when an INSERT encounters a conflict.
CREATE FUNCTION writ_ledger.lock_execution_quota()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    receipt writ_ledger.execution_receipt;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.tenant, NEW.project, NEW.idempotency_key, NEW.fingerprint, NEW.grant_label)
           IS DISTINCT FROM
           (OLD.tenant, OLD.project, OLD.idempotency_key, OLD.fingerprint, OLD.grant_label)
        THEN
            RAISE EXCEPTION 'execution receipt identity is immutable' USING ERRCODE = '23514';
        END IF;
        IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
            (OLD.status = 'reserved' AND NEW.status = 'dispatched')
            OR (OLD.status = 'dispatched' AND NEW.status IN (
                'unknown_reconcile', 'observed_success', 'observed_failure'
            ))
            OR (OLD.status = 'unknown_reconcile' AND NEW.status IN (
                'observed_success', 'observed_failure'
            ))
        ) THEN
            RAISE EXCEPTION 'invalid execution receipt transition' USING ERRCODE = '23514';
        END IF;
        IF NEW.permit IS DISTINCT FROM OLD.permit
           AND NOT (OLD.status = 'reserved' AND NEW.status = 'dispatched')
        THEN
            RAISE EXCEPTION 'execution permit is immutable after dispatch' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        receipt := OLD;
    ELSE
        receipt := NEW;
    END IF;
    PERFORM 1 FROM writ_migration.writer_admission
    WHERE tenant = receipt.tenant AND project = receipt.project FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'execution receipt scope is missing';
    END IF;
    PERFORM 1 FROM writ_ledger.tenant_quota WHERE tenant = receipt.tenant FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'execution quota is missing';
    END IF;
    RETURN receipt;
END;
$$;

CREATE FUNCTION writ_ledger.apply_execution_charge()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    added integer := 0;
    removed integer := 0;
BEGIN
    IF TG_OP <> 'DELETE' THEN
        added := NEW.outstanding_charge::integer;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        removed := OLD.outstanding_charge::integer;
    END IF;
    IF added <> removed THEN
        UPDATE writ_ledger.tenant_quota SET outstanding = outstanding + added - removed
        WHERE tenant = CASE WHEN TG_OP = 'DELETE' THEN OLD.tenant ELSE NEW.tenant END;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'execution quota did not persist';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER lock_execution_quota BEFORE INSERT OR UPDATE OR DELETE ON writ_ledger.execution_receipt
FOR EACH ROW EXECUTE FUNCTION writ_ledger.lock_execution_quota();
CREATE TRIGGER apply_execution_charge AFTER INSERT OR UPDATE OR DELETE ON writ_ledger.execution_receipt
FOR EACH ROW EXECUTE FUNCTION writ_ledger.apply_execution_charge();

CREATE TABLE writ_ledger.takeover_account (
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    operation_id uuid NOT NULL,
    outstanding bigint NOT NULL CHECK (outstanding >= 0),
    quota_limit bigint NOT NULL CHECK (quota_limit >= outstanding),
    next_permit bigint NOT NULL CHECK (next_permit >= 1),
    PRIMARY KEY (tenant, project, operation_id),
    FOREIGN KEY (tenant, project, operation_id)
        REFERENCES writ_migration.fence_receipt (tenant, project, operation_id)
);

CREATE FUNCTION writ_ledger.account_takeover()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    quota writ_ledger.tenant_quota;
    counted bigint;
    high_water bigint;
    largest_permit bigint;
BEGIN
    -- Fence advancement already holds the scope row. Receipt mutators must
    -- also take locks in scope, tenant quota, permit allocator order.
    SELECT * INTO quota FROM writ_ledger.tenant_quota
    WHERE tenant = NEW.tenant FOR UPDATE;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    PERFORM 1 FROM writ_ledger.takeover_role AS authority
    WHERE authority.tenant = NEW.tenant AND authority.project = NEW.project
      AND authority.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user)
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'enterprise takeover role is not bound to this scope';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM writ_migration.writer_admission AS admission
        WHERE admission.tenant = NEW.tenant AND admission.project = NEW.project
          AND admission.epoch = NEW.successor_epoch
          AND admission.source_digest = NEW.source_digest
          AND admission.staged_digest = NEW.staged_digest
          AND admission.admitted_epoch IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'enterprise takeover requires admitted scope and current successor';
    END IF;

    SELECT count(*) INTO counted FROM writ_ledger.execution_receipt
    WHERE tenant = NEW.tenant AND outstanding_charge;
    SELECT next_permit INTO STRICT high_water
    FROM writ_ledger.permit_allocator WHERE singleton FOR SHARE;
    -- Permits and their allocator share a global namespace.
    SELECT max(permit) INTO largest_permit
    FROM writ_ledger.execution_receipt WHERE permit IS NOT NULL;

    IF counted <> quota.outstanding OR largest_permit >= high_water THEN
        RAISE EXCEPTION 'enterprise takeover accounting does not reconcile';
    END IF;

    INSERT INTO writ_ledger.takeover_account
        (tenant, project, operation_id, outstanding, quota_limit, next_permit)
    VALUES (NEW.tenant, NEW.project, NEW.operation_id, counted, quota.quota_limit, high_water);
    RETURN NEW;
END;
$$;

CREATE TRIGGER account_takeover AFTER INSERT ON writ_migration.fence_receipt
FOR EACH ROW EXECUTE FUNCTION writ_ledger.account_takeover();

-- Keep the older admission-only advance usable on non-enterprise tenants.
-- An enrolled tenant cannot commit an epoch change through that path.
CREATE FUNCTION writ_ledger.require_accounted_takeover()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM writ_ledger.tenant_quota WHERE tenant = NEW.tenant)
       AND NOT EXISTS (
           SELECT 1 FROM writ_migration.fence_receipt AS receipt
           JOIN writ_ledger.takeover_account AS account USING (tenant, project, operation_id)
           WHERE tenant = NEW.tenant AND project = NEW.project
             AND receipt.source_digest = NEW.source_digest AND receipt.staged_digest = NEW.staged_digest
             AND receipt.predecessor_epoch = OLD.epoch AND receipt.successor_epoch = NEW.epoch
       )
    THEN
        RAISE EXCEPTION 'enterprise takeover requires an accounting receipt';
    END IF;
    RETURN NULL;
END;
$$;

CREATE FUNCTION writ_ledger.protect_enterprise_binding()
RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    IF (NEW.tenant, NEW.project, NEW.source_digest, NEW.staged_digest)
       IS DISTINCT FROM (OLD.tenant, OLD.project, OLD.source_digest, OLD.staged_digest)
       AND EXISTS (SELECT 1 FROM writ_ledger.tenant_quota WHERE tenant IN (OLD.tenant, NEW.tenant))
    THEN
        RAISE EXCEPTION 'enterprise admission binding is immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER protect_enterprise_binding
BEFORE UPDATE OF tenant, project, source_digest, staged_digest ON writ_migration.writer_admission
FOR EACH ROW EXECUTE FUNCTION writ_ledger.protect_enterprise_binding();

CREATE CONSTRAINT TRIGGER require_accounted_takeover
AFTER UPDATE ON writ_migration.writer_admission
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW WHEN (OLD.epoch IS DISTINCT FROM NEW.epoch)
EXECUTE FUNCTION writ_ledger.require_accounted_takeover();

CREATE FUNCTION writ_ledger.can_take_over(p_tenant text, p_project text)
RETURNS boolean
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM writ_ledger.takeover_role AS authority
        JOIN writ_ledger.tenant_quota AS quota USING (tenant)
        WHERE authority.tenant = p_tenant AND authority.project = p_project
          AND authority.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user)
    );
$$;

CREATE FUNCTION writ_ledger.advance_accounted_fence(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_operation_id uuid
)
RETURNS TABLE (predecessor_epoch bigint, successor_epoch bigint, outstanding bigint,
               quota_limit bigint, next_permit bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    fence writ_migration.fence_receipt;
BEGIN
    -- Hold the identity row against revocation until this transaction ends.
    PERFORM 1 FROM writ_ledger.takeover_role AS authority
    WHERE authority.tenant = p_tenant AND authority.project = p_project
      AND authority.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user)
    FOR SHARE;
    IF NOT FOUND OR NOT writ_ledger.can_take_over(p_tenant, p_project) THEN
        RETURN;
    END IF;

    SELECT * INTO fence FROM writ_migration.advance_fence_with_receipt(
        p_tenant, p_project, p_source, p_staged, p_epoch, p_operation_id);
    IF NOT FOUND THEN
        RETURN;
    END IF;
    RETURN QUERY SELECT fence.predecessor_epoch, fence.successor_epoch,
                        account.outstanding, account.quota_limit, account.next_permit
    FROM writ_ledger.takeover_account AS account
    WHERE account.tenant = p_tenant AND account.project = p_project
      AND account.operation_id = p_operation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'enterprise takeover accounting receipt is missing';
    END IF;
END;
$$;

CREATE FUNCTION writ_ledger.read_accounted_fence(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_predecessor bigint, p_operation_id uuid
)
RETURNS TABLE (epoch bigint, admitted_epoch bigint, predecessor_epoch bigint,
               successor_epoch bigint, outstanding bigint, quota_limit bigint,
               next_permit bigint)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT admission.epoch, admission.admitted_epoch, receipt.predecessor_epoch,
           receipt.successor_epoch, account.outstanding, account.quota_limit, account.next_permit
    FROM writ_migration.writer_admission AS admission
    JOIN writ_ledger.takeover_role AS authority USING (tenant, project)
    JOIN writ_ledger.tenant_quota AS quota USING (tenant)
    LEFT JOIN writ_migration.fence_receipt AS receipt
      ON receipt.tenant = admission.tenant AND receipt.project = admission.project
      AND receipt.operation_id = p_operation_id AND receipt.predecessor_epoch = p_predecessor
      AND receipt.source_digest = admission.source_digest AND receipt.staged_digest = admission.staged_digest
    LEFT JOIN writ_ledger.takeover_account AS account
      ON account.tenant = receipt.tenant AND account.project = receipt.project
      AND account.operation_id = receipt.operation_id
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND (p_epoch IS NULL OR admission.epoch = p_epoch)
      AND authority.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user);
$$;

-- Observation is one fenced transition of a previously dispatched receipt.
-- Only the governed broker observer may receive EXECUTE on this routine.
CREATE TABLE writ_ledger.observation_event (
    tenant text COLLATE "C" NOT NULL,
    idempotency_key text COLLATE "C" NOT NULL,
    epoch bigint NOT NULL CHECK (epoch > 0),
    status text COLLATE "C" NOT NULL CHECK (status IN ('observed_success', 'observed_failure')),
    permit bigint NOT NULL CHECK (permit > 0),
    PRIMARY KEY (tenant, idempotency_key),
    FOREIGN KEY (tenant, idempotency_key) REFERENCES writ_ledger.execution_receipt (tenant, idempotency_key)
);

CREATE FUNCTION writ_ledger.observe_execution(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_key text, p_fingerprint text, p_status text
)
RETURNS TABLE (epoch bigint, observed boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    dispatched_permit bigint;
BEGIN
    epoch := writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, true);
    observed := false;
    IF epoch = p_epoch AND p_status IN ('observed_success', 'observed_failure') THEN
        -- Serialize tenant accounting before taking the receipt lock.
        PERFORM 1 FROM writ_ledger.tenant_quota WHERE tenant = p_tenant FOR UPDATE;
        UPDATE writ_ledger.execution_receipt AS receipt SET status = p_status
        WHERE receipt.tenant = p_tenant AND receipt.project = p_project
          AND receipt.idempotency_key = p_key AND receipt.fingerprint = p_fingerprint
          AND receipt.status = 'dispatched'
        RETURNING receipt.permit INTO dispatched_permit;
        IF FOUND THEN
            INSERT INTO writ_ledger.observation_event (tenant, idempotency_key, epoch, status, permit)
            VALUES (p_tenant, p_key, p_epoch, p_status, dispatched_permit);
            IF NOT FOUND THEN
                RAISE EXCEPTION 'observation event did not persist';
            END IF;
            observed := true;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;

-- One snapshot for recovery. Returning the current authorized epoch even for
-- an empty scan allows the caller to distinguish a fenced connection.
CREATE INDEX execution_pending_scope ON writ_ledger.execution_receipt (tenant, project, idempotency_key)
    WHERE status IN ('dispatched', 'unknown_reconcile');

CREATE FUNCTION writ_ledger.read_pending_execution(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint
)
RETURNS TABLE (epoch bigint, idempotency_key text, fingerprint text, status text, permit bigint)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT admission.epoch, receipt.idempotency_key, receipt.fingerprint, receipt.status, receipt.permit
    FROM writ_migration.writer_admission AS admission
    JOIN writ_ledger.scope_role AS authority USING (tenant, project)
    LEFT JOIN writ_ledger.execution_receipt AS receipt
        ON admission.epoch = p_epoch AND receipt.tenant = admission.tenant AND receipt.project = admission.project
        AND receipt.status IN ('dispatched', 'unknown_reconcile')
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND admission.admitted_epoch IS NOT NULL
      AND authority.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user);
$$;

CREATE TABLE writ_ledger.reconciliation_event (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant text COLLATE "C" NOT NULL,
    idempotency_key text COLLATE "C" NOT NULL,
    epoch bigint NOT NULL CHECK (epoch > 0),
    status text COLLATE "C" NOT NULL CHECK (status IN ('observed_success','observed_failure','unknown_reconcile')),
    permit bigint CHECK (permit > 0),
    evidence text NOT NULL CHECK (evidence IN ('adapter_record','none')),
    CHECK ((status = 'unknown_reconcile') = (evidence = 'none')),
    CHECK (evidence <> 'adapter_record' OR permit IS NOT NULL),
    UNIQUE (tenant, idempotency_key, status),
    FOREIGN KEY (tenant, idempotency_key) REFERENCES writ_ledger.execution_receipt (tenant, idempotency_key)
);

-- The broker holds exclusive effect coordination across scan, external
-- observation and this commit. These arrays contain its evidenced outcomes.
CREATE FUNCTION writ_ledger.reconcile_execution(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_keys text[], p_fingerprints text[], p_permits bigint[], p_outcomes text[]
)
RETURNS TABLE (epoch bigint, successes bigint, failures bigint, unknowns bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    requested integer := cardinality(p_keys);
    changed bigint;
BEGIN
    epoch := writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, true);
    IF epoch IS NULL OR epoch IS DISTINCT FROM p_epoch THEN
        RETURN NEXT;
        RETURN;
    END IF;
    IF requested IS NULL OR cardinality(p_fingerprints) IS DISTINCT FROM requested
       OR cardinality(p_permits) IS DISTINCT FROM requested OR cardinality(p_outcomes) IS DISTINCT FROM requested THEN
        RAISE EXCEPTION 'inconsistent reconciliation batch' USING ERRCODE = '22023';
    END IF;
    PERFORM 1 FROM writ_ledger.tenant_quota WHERE tenant = p_tenant FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'execution quota is missing';
    END IF;
    WITH resolved AS (
        UPDATE writ_ledger.execution_receipt AS receipt SET status = proof.outcome
        FROM unnest(p_keys, p_fingerprints, p_permits, p_outcomes) AS proof(key, fingerprint, permit, outcome)
        WHERE receipt.tenant = p_tenant AND receipt.project = p_project AND receipt.idempotency_key = proof.key
          AND receipt.fingerprint = proof.fingerprint AND receipt.permit = proof.permit
          AND receipt.status IN ('dispatched', 'unknown_reconcile')
          AND proof.outcome IN ('observed_success', 'observed_failure')
        RETURNING receipt.tenant, receipt.idempotency_key, receipt.status, receipt.permit
    ), recorded AS (
        INSERT INTO writ_ledger.reconciliation_event (tenant, idempotency_key, epoch, status, permit, evidence)
        SELECT tenant, idempotency_key, p_epoch, status, permit, 'adapter_record' FROM resolved
        RETURNING status
    )
    SELECT count(*) FILTER (WHERE status = 'observed_success'),
           count(*) FILTER (WHERE status = 'observed_failure')
      INTO successes, failures FROM recorded;
    IF successes + failures <> requested THEN
        -- Also catches repeated receipt keys, missing permits and stale proofs.
        RAISE EXCEPTION 'reconciliation evidence conflicts with receipt' USING ERRCODE = 'W0001';
    END IF;
    WITH unresolved AS (
        UPDATE writ_ledger.execution_receipt AS receipt SET status = 'unknown_reconcile'
        WHERE receipt.tenant = p_tenant AND receipt.project = p_project AND receipt.status = 'dispatched'
        RETURNING receipt.tenant, receipt.idempotency_key, receipt.status, receipt.permit
    ), recorded AS (
        INSERT INTO writ_ledger.reconciliation_event (tenant, idempotency_key, epoch, status, permit, evidence)
        SELECT tenant, idempotency_key, p_epoch, status, permit, 'none' FROM unresolved
        RETURNING 1
    )
    SELECT (SELECT count(*) FROM unresolved), count(*) INTO changed, unknowns FROM recorded;
    IF changed <> unknowns OR EXISTS (
        SELECT FROM writ_ledger.execution_receipt
        WHERE tenant = p_tenant AND project = p_project AND status = 'dispatched'
    ) THEN
        RAISE EXCEPTION 'unresolved reconciliation event did not persist';
    END IF;
    RETURN NEXT;
END;
$$;

-- Recovery requires the exact original request and admitted project. A
-- tenant-wide key bound to another project must not disclose any receipt.
CREATE FUNCTION writ_ledger.read_execution_receipt(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_idempotency_key text, p_fingerprint text
)
RETURNS TABLE (epoch bigint, status text, permit bigint)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT admission.epoch, receipt.status, receipt.permit
    FROM writ_migration.writer_admission AS admission
    JOIN writ_ledger.scope_role AS authority USING (tenant, project)
    LEFT JOIN writ_ledger.execution_receipt AS receipt
        ON admission.epoch = p_epoch
        AND receipt.tenant = admission.tenant AND receipt.project = admission.project
        AND receipt.idempotency_key = p_idempotency_key AND receipt.fingerprint = p_fingerprint
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND admission.admitted_epoch IS NOT NULL
      AND authority.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user);
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA writ_ledger FROM PUBLIC;
COMMIT;
