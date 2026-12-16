-- Scoped, pre-admission historical evidence. Only the deployment owner writes plans.
BEGIN;
CREATE TABLE writ_migration.history_install_plan (
    tenant text COLLATE "C", project text COLLATE "C",
    installer name NOT NULL,
    target_sha256 text NOT NULL CHECK (target_sha256 ~ '^[a-f0-9]{64}$'),
    archive_sha256 text NOT NULL CHECK (archive_sha256 ~ '^[a-f0-9]{64}$'),
    records_sha256 text NOT NULL CHECK (records_sha256 ~ '^[a-f0-9]{64}$'),
    PRIMARY KEY (tenant, project),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission
);
CREATE TABLE writ_migration.historical_projection (
    tenant text COLLATE "C", project text COLLATE "C",
    target_sha256 text NOT NULL, archive_sha256 text NOT NULL, records_sha256 text NOT NULL,
    source_digest text NOT NULL, staged_digest text NOT NULL, epoch bigint NOT NULL,
    records jsonb NOT NULL,
    PRIMARY KEY (tenant, project),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission
);

-- The empty historical slot is checked on first install. This pin identifies
-- the specific target and its admission record across rename, failover and retry.
CREATE FUNCTION writ_migration.history_target_sha256(a writ_migration.writer_admission)
RETURNS text LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT encode(sha256(convert_to(jsonb_build_array('writ-history-target/1',
        (SELECT system_identifier::text FROM pg_control_system()),
        (SELECT oid::bigint FROM pg_database WHERE datname=current_database()),
        a.tenant,a.project,a.source_digest,a.staged_digest,a.epoch,a.admitted_epoch)::text,'UTF8')),'hex')
$$;

CREATE FUNCTION writ_migration.install_historical_projection(
    p_tenant text, p_project text, p_source text, p_stage text, p_epoch bigint,
    p_archive text, p_records jsonb
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    admission writ_migration.writer_admission;
    plan writ_migration.history_install_plan;
    retained writ_migration.historical_projection;
    pin text;
BEGIN
    SELECT * INTO STRICT admission FROM writ_migration.writer_admission
       WHERE (tenant, project)=(p_tenant,p_project) FOR UPDATE;
    SELECT * INTO STRICT plan FROM writ_migration.history_install_plan
       WHERE (tenant, project)=(p_tenant,p_project) FOR SHARE;
    IF session_user IS DISTINCT FROM plan.installer OR admission.admitted_epoch IS NOT NULL
       OR (p_source,p_stage,p_epoch) IS DISTINCT FROM
          (admission.source_digest,admission.staged_digest,admission.epoch)
       OR writ_migration.history_target_sha256(admission) IS DISTINCT FROM plan.target_sha256
       OR p_archive IS DISTINCT FROM plan.archive_sha256 THEN
        RAISE EXCEPTION 'historical installation binding differs';
    END IF;
    pin := encode(sha256(convert_to(p_records::text,'UTF8')),'hex');
    IF pin IS DISTINCT FROM plan.records_sha256 OR jsonb_typeof(p_records) <> 'object'
       OR p_tenant IN ('','*') OR p_project IN ('','*') THEN
        RAISE EXCEPTION 'historical inventory differs';
    END IF;
    -- Only data explicitly reviewed for this single scope may be installed.
    -- Archive labels, permits, statuses and source sequence numbers are inert.
    IF NOT p_records ?& ARRAY['staged_execution_receipt','staged_receipt_event',
                               'staged_grant_use','staged_reconciliation']
       OR EXISTS (SELECT FROM jsonb_each(p_records) s
           WHERE s.key NOT IN ('staged_execution_receipt','staged_receipt_event','staged_grant_use',
                               'staged_reconciliation','staged_approval_request','staged_request_creation',
                               'staged_revocation') OR jsonb_typeof(s.value)<>'array')
       OR EXISTS (SELECT FROM jsonb_each(p_records) s, LATERAL jsonb_array_elements(s.value) r
           WHERE (r->>'tenant',r->>'project') IS DISTINCT FROM (p_tenant,p_project)) THEN
        RAISE EXCEPTION 'foreign or unsupported historical stream';
    END IF;
    SELECT * INTO retained FROM writ_migration.historical_projection
        WHERE (tenant,project)=(p_tenant,p_project);
    IF FOUND THEN
        IF (retained.target_sha256,retained.archive_sha256,retained.records_sha256,
            retained.source_digest,retained.staged_digest,retained.epoch,retained.records)
            IS DISTINCT FROM (plan.target_sha256,p_archive,pin,p_source,p_stage,p_epoch,p_records) THEN
            RAISE EXCEPTION 'conflicting installed historical projection';
        END IF;
    ELSE
        INSERT INTO writ_migration.historical_projection VALUES
            (p_tenant,p_project,plan.target_sha256,p_archive,pin,p_source,p_stage,p_epoch,p_records);
    END IF;
    RETURN pin;
END;
$$;

-- Recovery after admission or epoch advancement only reads the retained
-- projection. Reconstruct the original target binding using its stored epoch.
CREATE FUNCTION writ_migration.recover_historical_projection(
    p_tenant text, p_project text, p_source text, p_stage text, p_epoch bigint,
    p_archive text, p_records jsonb
) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT h.records_sha256
    FROM writ_migration.historical_projection h
    JOIN writ_migration.history_install_plan p USING (tenant, project)
    WHERE (h.tenant,h.project,h.source_digest,h.staged_digest,h.epoch,h.archive_sha256)
        =(p_tenant,p_project,p_source,p_stage,p_epoch,p_archive)
      AND session_user=p.installer AND (h.target_sha256,h.archive_sha256,h.records_sha256)
        =(p.target_sha256,p.archive_sha256,p.records_sha256)
      AND h.target_sha256=writ_migration.history_target_sha256(
        ROW(h.tenant,h.project,h.source_digest,h.staged_digest,h.epoch,NULL)::writ_migration.writer_admission)
      AND h.records=p_records AND h.records_sha256=encode(sha256(convert_to(h.records::text,'UTF8')),'hex')
$$;

REVOKE ALL ON FUNCTION writ_migration.history_target_sha256(writ_migration.writer_admission),
    writ_migration.install_historical_projection(text,text,text,text,bigint,text,jsonb),
    writ_migration.recover_historical_projection(text,text,text,text,bigint,text,jsonb) FROM PUBLIC;
REVOKE ALL ON writ_migration.history_install_plan, writ_migration.historical_projection FROM PUBLIC;
COMMIT;
