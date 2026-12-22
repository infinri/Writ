-- Apply once as the verified staging schema owner after enterprise_accounting.sql.
BEGIN;

CREATE OR REPLACE FUNCTION writ_ledger.read_accounted_fence(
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

-- D-035 lifecycle failures retain definite and possible progress with the
-- same refusal event. The effect stage covers an uncertain external result.
CREATE TABLE writ_ledger.failure_record (
    audit_seq bigint PRIMARY KEY REFERENCES writ_ledger.audit_event (sequence),
    transaction_name text NOT NULL CHECK (transaction_name IN ('reserve','dispatch','adapter','observe')),
    stage text NOT NULL CHECK (stage IN ('begin','body','commit','effect')),
    category text NOT NULL,
    code text NOT NULL,
    progress text NOT NULL CHECK (progress IN ('no_change','reserved','dispatched_without_effect','dispatched_with_effect','observed')),
    possible_progress text NOT NULL CHECK (possible_progress IN ('no_change','reserved','dispatched_without_effect','dispatched_with_effect','observed')),
    outcome_unknown boolean NOT NULL
);

CREATE FUNCTION writ_ledger.record_failure(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_refusal text, p_transaction text, p_stage text, p_category text, p_code text,
    p_progress text, p_possible text, p_unknown boolean
)
RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    current_epoch bigint;
BEGIN
    current_epoch := writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, true);
    IF current_epoch = p_epoch THEN
        WITH refusal AS (
            INSERT INTO writ_ledger.audit_event (tenant, project, epoch, event_class, code)
            VALUES (p_tenant, p_project, p_epoch, 'refusal', p_refusal)
            RETURNING sequence
        )
        INSERT INTO writ_ledger.failure_record (audit_seq, transaction_name, stage, category,
                                               code, progress, possible_progress, outcome_unknown)
        SELECT sequence, p_transaction, p_stage, p_category, p_code, p_progress, p_possible, p_unknown FROM refusal;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'lifecycle failure record did not persist';
        END IF;
    END IF;
    RETURN current_epoch;
END;
$$;

REVOKE ALL ON FUNCTION
    writ_ledger.observe_execution(text,text,text,text,bigint,text,text,text),
    writ_ledger.read_pending_execution(text,text,text,text,bigint),
    writ_ledger.reconcile_execution(text,text,text,text,bigint,text[],text[],bigint[],text[]),
    writ_ledger.record_failure(text,text,text,text,bigint,text,text,text,text,text,text,text,boolean)
FROM PUBLIC;
COMMIT;
