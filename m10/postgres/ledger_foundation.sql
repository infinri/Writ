-- Install as the migration schema owner after writer_admission.sql.
BEGIN;
CREATE SCHEMA writ_ledger;
REVOKE ALL ON SCHEMA writ_ledger FROM PUBLIC;

-- Provision only from the governed deployment path. Each allowed connection
-- login is bound to an exact scope. Role switching cannot change session_user.
CREATE TABLE writ_ledger.scope_role (
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    login_role regrole NOT NULL,
    PRIMARY KEY (tenant, project, login_role),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);

CREATE TABLE writ_ledger.time_floor (
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    floor_s bigint NOT NULL,
    floor_ns integer NOT NULL CHECK (floor_ns BETWEEN 0 AND 999999999),
    PRIMARY KEY (tenant, project),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);

CREATE TABLE writ_ledger.audit_event (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    epoch bigint NOT NULL CHECK (epoch >= 1),
    event_class text NOT NULL CHECK (event_class IN ('refusal', 'clock', 'approval')),
    code text NOT NULL,
    effective text,
    wall text,
    floor text,
    operator_id text,
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);
CREATE INDEX audit_event_scope_sequence ON writ_ledger.audit_event (tenant, project, sequence);

-- Internal helpers are executable only by the schema owner. Do not
-- expose state (including the current epoch) if login or inventory differs.
CREATE FUNCTION writ_ledger.current_epoch(
    p_tenant text, p_project text, p_source text, p_staged text, p_write boolean
)
RETURNS bigint
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    current_epoch bigint;
BEGIN
    IF p_write THEN
        -- Fixed per-scope lock order. Writer admission and fence change use
        -- this row as well. Allocate audit sequence numbers after acquiring it.
        SELECT admission.epoch INTO current_epoch
        FROM writ_migration.writer_admission AS admission
        JOIN writ_ledger.scope_role AS scope USING (tenant, project)
        WHERE admission.tenant = p_tenant AND admission.project = p_project
          AND admission.source_digest = p_source AND admission.staged_digest = p_staged
          AND scope.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user)
          AND admission.admitted_epoch IS NOT NULL
        FOR UPDATE OF admission FOR SHARE OF scope;
    ELSE
        SELECT admission.epoch INTO current_epoch
        FROM writ_migration.writer_admission AS admission
        JOIN writ_ledger.scope_role AS scope USING (tenant, project)
        WHERE admission.tenant = p_tenant AND admission.project = p_project
          AND admission.source_digest = p_source AND admission.staged_digest = p_staged
          AND scope.login_role::oid = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = session_user)
          AND admission.admitted_epoch IS NOT NULL;
    END IF;
    RETURN current_epoch;
END;
$$;

CREATE FUNCTION writ_ledger.read_floor(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint
)
RETURNS TABLE (epoch bigint, floor_s bigint, floor_ns integer)
LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT authority.epoch, floor.floor_s, floor.floor_ns
    FROM writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, false)
        AS authority(epoch)
    LEFT JOIN writ_ledger.time_floor AS floor ON floor.tenant = p_tenant
        AND floor.project = p_project AND authority.epoch = p_epoch
    WHERE authority.epoch IS NOT NULL;
$$;

CREATE FUNCTION writ_ledger.raise_floor(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_floor_s bigint, p_floor_ns integer
)
RETURNS TABLE (epoch bigint, floor_s bigint, floor_ns integer)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    epoch := writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, true);
    IF epoch IS NULL THEN
        RETURN;
    END IF;
    IF epoch = p_epoch THEN
        INSERT INTO writ_ledger.time_floor AS prior (tenant, project, floor_s, floor_ns)
        VALUES (p_tenant, p_project, p_floor_s, p_floor_ns)
        ON CONFLICT (tenant, project) DO UPDATE SET floor_s = excluded.floor_s,
            floor_ns = excluded.floor_ns
        WHERE (excluded.floor_s, excluded.floor_ns) > (prior.floor_s, prior.floor_ns);
        SELECT floor.floor_s, floor.floor_ns INTO STRICT floor_s, floor_ns
        FROM writ_ledger.time_floor AS floor
        WHERE floor.tenant = p_tenant AND floor.project = p_project;
    END IF;
    RETURN NEXT;
END;
$$;

CREATE FUNCTION writ_ledger.append_audit(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_event_class text, p_code text, p_effective text, p_wall text, p_floor text,
    p_operator_id text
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
        IF p_event_class NOT IN ('refusal', 'clock') THEN
            RAISE EXCEPTION 'unsupported direct audit event class' USING ERRCODE = '23514';
        END IF;
        INSERT INTO writ_ledger.audit_event
            (tenant, project, epoch, event_class, code, effective, wall, floor, operator_id)
        VALUES
            (p_tenant, p_project, p_epoch, p_event_class, p_code, p_effective, p_wall, p_floor,
             p_operator_id);
        IF NOT FOUND THEN
            RAISE EXCEPTION 'audit event did not persist';
        END IF;
    END IF;
    RETURN current_epoch;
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

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA writ_ledger FROM PUBLIC;
COMMIT;
