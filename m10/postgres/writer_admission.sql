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

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA writ_migration FROM PUBLIC;
COMMIT;
