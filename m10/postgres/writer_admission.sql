-- Apply as the schema owner to an empty staging database.
BEGIN;
CREATE SCHEMA writ_migration;
REVOKE ALL ON SCHEMA writ_migration FROM PUBLIC;

CREATE TABLE writ_migration.writer_admission (
    tenant text COLLATE "C" NOT NULL CHECK (tenant <> ''),
    project text COLLATE "C" NOT NULL CHECK (project <> ''),
    source_digest text COLLATE "C" NOT NULL CHECK (source_digest ~ '^[0-9a-f]{64}$'),
    staged_digest text COLLATE "C" NOT NULL CHECK (staged_digest ~ '^[0-9a-f]{64}$'),
    epoch bigint NOT NULL CHECK (epoch >= 1),
    admitted_epoch bigint CHECK (admitted_epoch BETWEEN 1 AND epoch),
    PRIMARY KEY (tenant, project)
);

CREATE TABLE writ_migration.fence_receipt (
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    operation_id uuid NOT NULL,
    source_digest text COLLATE "C" NOT NULL CHECK (source_digest ~ '^[0-9a-f]{64}$'),
    staged_digest text COLLATE "C" NOT NULL CHECK (staged_digest ~ '^[0-9a-f]{64}$'),
    predecessor_epoch bigint NOT NULL CHECK (predecessor_epoch >= 1),
    successor_epoch bigint NOT NULL CHECK (successor_epoch = predecessor_epoch + 1),
    PRIMARY KEY (tenant, project, operation_id),
    UNIQUE (tenant, project, predecessor_epoch),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);

-- A matching row with NULL admitted_epoch records durable absence. No row
-- means the binding did not match. Pass NULL for p_epoch to discover the
-- current fence after an uncertain advance.
CREATE FUNCTION writ_migration.read_admission(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint
)
RETURNS SETOF writ_migration.writer_admission
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT admission.*
    FROM writ_migration.writer_admission AS admission
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND (p_epoch IS NULL OR admission.epoch = p_epoch);
$$;

-- The caller supplies an already-authorized exact migration identity and fence.
-- An empty result is a conflict. Replay returns the original admitted epoch.
CREATE FUNCTION writ_migration.record_admission(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint
)
RETURNS SETOF writ_migration.writer_admission
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    -- Matching replays can coexist, but hold the fence through commit.
    RETURN QUERY
    SELECT admission.*
    FROM writ_migration.writer_admission AS admission
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND admission.epoch = p_epoch AND admission.admitted_epoch IS NOT NULL
    FOR SHARE;
    IF FOUND THEN
        RETURN;
    END IF;

    -- Concurrent first-admission callers serialize here.
    RETURN QUERY
    UPDATE writ_migration.writer_admission AS admission
    SET admitted_epoch = COALESCE(admission.admitted_epoch, admission.epoch)
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND admission.epoch = p_epoch
    RETURNING admission.*;
END;
$$;

CREATE FUNCTION writ_migration.advance_fence(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint
)
RETURNS SETOF writ_migration.writer_admission
LANGUAGE sql
SET search_path = pg_catalog
AS $$
    UPDATE writ_migration.writer_admission AS admission
    SET epoch = admission.epoch + 1
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND admission.epoch = p_epoch
    RETURNING admission.*;
$$;

CREATE FUNCTION writ_migration.read_fence_receipt(
    p_tenant text, p_project text, p_source text, p_staged text,
    p_epoch bigint, p_operation_id uuid
)
RETURNS SETOF writ_migration.fence_receipt
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT receipt.*
    FROM writ_migration.fence_receipt AS receipt
    JOIN writ_migration.writer_admission AS admission USING (tenant, project)
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
      AND receipt.source_digest = p_source AND receipt.staged_digest = p_staged
      AND receipt.predecessor_epoch = p_epoch AND receipt.operation_id = p_operation_id;
$$;

CREATE FUNCTION writ_migration.advance_fence_with_receipt(
    p_tenant text, p_project text, p_source text, p_staged text,
    p_epoch bigint, p_operation_id uuid
)
RETURNS SETOF writ_migration.fence_receipt
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    current_epoch bigint;
    first_admitted_epoch bigint;
    successor bigint;
    retained writ_migration.writer_admission;
    prior writ_migration.fence_receipt;
BEGIN
    IF p_operation_id IS NULL OR p_epoch IS NULL THEN
        RETURN;
    END IF;

    -- All advances and writer admission use the same scope row for fencing.
    SELECT admission.epoch, admission.admitted_epoch INTO current_epoch, first_admitted_epoch
    FROM writ_migration.writer_admission AS admission
    WHERE admission.tenant = p_tenant AND admission.project = p_project
      AND admission.source_digest = p_source AND admission.staged_digest = p_staged
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN;
    END IF;

    SELECT receipt.* INTO prior
    FROM writ_migration.fence_receipt AS receipt
    WHERE receipt.tenant = p_tenant AND receipt.project = p_project
      AND receipt.operation_id = p_operation_id;
    IF FOUND THEN
        IF prior.predecessor_epoch = p_epoch AND prior.source_digest = p_source AND prior.staged_digest = p_staged THEN
            RETURN NEXT prior;
        END IF;
        RETURN;
    END IF;
    IF current_epoch <> p_epoch THEN
        RETURN;
    END IF;

    UPDATE writ_migration.writer_admission AS admission
    SET epoch = current_epoch + 1
    WHERE admission.tenant = p_tenant AND admission.project = p_project
    RETURNING admission.epoch INTO successor;
    IF successor IS DISTINCT FROM current_epoch + 1 THEN
        RAISE EXCEPTION 'migration fence advance did not persist';
    END IF;

    INSERT INTO writ_migration.fence_receipt
        (tenant, project, operation_id, source_digest, staged_digest, predecessor_epoch, successor_epoch)
    VALUES (p_tenant, p_project, p_operation_id, p_source, p_staged, current_epoch, successor);

    -- Re-read the retained records after statement triggers have finished.
    SELECT admission.* INTO retained
    FROM writ_migration.writer_admission AS admission
    WHERE admission.tenant = p_tenant AND admission.project = p_project;
    IF retained IS DISTINCT FROM ROW(p_tenant, p_project, p_source, p_staged, successor, first_admitted_epoch)
        ::writ_migration.writer_admission THEN
        RAISE EXCEPTION 'migration fence advance did not persist';
    END IF;
    SELECT receipt.* INTO prior
    FROM writ_migration.fence_receipt AS receipt
    WHERE receipt.tenant = p_tenant AND receipt.project = p_project
      AND receipt.operation_id = p_operation_id;
    IF prior IS DISTINCT FROM ROW(p_tenant, p_project, p_operation_id, p_source, p_staged, current_epoch, successor)
        ::writ_migration.fence_receipt THEN
        RAISE EXCEPTION 'migration fence receipt did not persist';
    END IF;
    RETURN NEXT prior;
END;
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA writ_migration FROM PUBLIC;
COMMIT;
