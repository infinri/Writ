-- Install after ledger_foundation.sql. This operation can only create pending requests.
BEGIN;
CREATE TABLE writ_ledger.approval_request (
    request_id text COLLATE "C" PRIMARY KEY CHECK (request_id <> ''),
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    context text NOT NULL,
    context_fingerprint text COLLATE "C" NOT NULL,
    created_at text NOT NULL,
    expires_at text NOT NULL,
    status text NOT NULL CHECK (status IN ('pending','approved','denied','expired')),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission (tenant, project)
);
CREATE TABLE writ_ledger.approval_request_event (
    audit_seq bigint PRIMARY KEY REFERENCES writ_ledger.audit_event (sequence),
    request_id text COLLATE "C" NOT NULL UNIQUE REFERENCES writ_ledger.approval_request (request_id),
    request_fingerprint text NOT NULL,
    policy_bundle_sha text NOT NULL,
    provenance_version text NOT NULL CHECK (provenance_version = 'writ-provenance-2')
);

CREATE FUNCTION writ_ledger.record_approval_request(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_id text, p_context text, p_context_fingerprint text, p_created text,
    p_expires text, p_request_fingerprint text, p_policy text
)
RETURNS TABLE (epoch bigint, created boolean, status text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    event_seq bigint;
BEGIN
    epoch := writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, true);
    IF epoch IS NULL OR epoch IS DISTINCT FROM p_epoch THEN
        RETURN NEXT;
        RETURN;
    END IF;
    INSERT INTO writ_ledger.approval_request
        (tenant, project, request_id, context, context_fingerprint, created_at, expires_at, status)
    VALUES (p_tenant, p_project, p_id, p_context, p_context_fingerprint, p_created, p_expires, 'pending')
    ON CONFLICT (request_id) DO NOTHING;
    created := FOUND;
    SELECT r.status INTO status FROM writ_ledger.approval_request AS r
    WHERE r.tenant = p_tenant AND r.project = p_project AND r.request_id = p_id;
    IF created THEN
        IF status IS DISTINCT FROM 'pending' THEN
            RAISE EXCEPTION 'pending approval request did not persist';
        END IF;
        INSERT INTO writ_ledger.audit_event (tenant, project, epoch, event_class, code, effective)
        VALUES (p_tenant, p_project, p_epoch, 'approval', 'request_created', p_created)
        RETURNING sequence INTO STRICT event_seq;
        INSERT INTO writ_ledger.approval_request_event
            (audit_seq, request_id, request_fingerprint, policy_bundle_sha, provenance_version)
        VALUES (event_seq, p_id, p_request_fingerprint, p_policy, 'writ-provenance-2');
        IF NOT FOUND THEN
            RAISE EXCEPTION 'approval request event did not persist';
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.record_approval_request(text,text,text,text,bigint,text,text,text,text,text,text,text) FROM PUBLIC;
COMMIT;
