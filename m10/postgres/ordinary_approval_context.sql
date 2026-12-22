-- Upgrade the ordinary request writer without changing its existing EXECUTE grants.
BEGIN;
CREATE FUNCTION writ_ledger.is_ordinary_approval_context(
    body text, digest text, req text, t text, p text, created text, expires text, fingerprint text, bundle text
) RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
    SELECT CASE WHEN body IS JSON OBJECT WITH UNIQUE KEYS THEN coalesce(
        (body::jsonb ->> 'context') = 'writ.approval-request-context.v1'
        AND (body::jsonb -> 'delegation_chain') = '"unavailable"'::jsonb
        AND NOT (body::jsonb ?| ARRAY['kernel_reference','recovery_lineage'])
        AND body::jsonb @> jsonb_build_object('request_id',req,'tenant_id',t,'project_id',p,
                'created_at',created,'expires_at',expires,'request_fingerprint',fingerprint,'policy_bundle_sha',bundle)
        AND digest = 'sha256:' || encode(sha256(convert_to(body,'UTF8')),'hex'), false)
    ELSE false END
$$;
REVOKE ALL ON FUNCTION writ_ledger.is_ordinary_approval_context(text,text,text,text,text,text,text,text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.record_approval_request(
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
    IF NOT writ_ledger.is_ordinary_approval_context(p_context, p_context_fingerprint, p_id, p_tenant,
            p_project, p_created, p_expires, p_request_fingerprint, p_policy) THEN
        RAISE EXCEPTION 'ordinary pending approval context required' USING ERRCODE='23514';
    END IF;
    INSERT INTO writ_ledger.approval_request
        (tenant, project, request_id, context, context_fingerprint, created_at, expires_at, status)
    VALUES (p_tenant, p_project, p_id, p_context, p_context_fingerprint, p_created, p_expires, 'pending')
    ON CONFLICT (request_id) DO NOTHING;
    created := FOUND;
    SELECT r.status INTO status FROM writ_ledger.approval_request AS r
    WHERE r.tenant = p_tenant AND r.project = p_project AND r.request_id = p_id;
    -- Earlier writers could persist a delegated manifest without its authority.
    -- Preserve that history, but never return it as an ordinary pending request.
    IF NOT created AND status = 'pending' AND NOT EXISTS (
        SELECT FROM writ_ledger.approval_request r
        JOIN writ_ledger.approval_request_event ev USING (request_id)
        WHERE r.tenant=p_tenant AND r.project=p_project AND r.request_id=p_id
          AND writ_ledger.is_ordinary_approval_context(r.context, r.context_fingerprint, p_id,
                  p_tenant, p_project, r.created_at, r.expires_at, ev.request_fingerprint, ev.policy_bundle_sha)
    ) THEN
        RAISE EXCEPTION 'stored approval requires its originating authority' USING ERRCODE='23514';
    END IF;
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
COMMIT;
