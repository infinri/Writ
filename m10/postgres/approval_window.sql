-- Upgrade the common check used by pending request creation, replay and expiry.
BEGIN;
CREATE FUNCTION writ_ledger.valid_approval_window(created text, expires text)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
BEGIN
    RETURN writ_ledger.approval_instant(created) < writ_ledger.approval_instant(expires);
EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
    -- A legacy row keeps its original bytes and requires its originating owner.
    RETURN false;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.valid_approval_window(text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.is_ordinary_approval_context(
    body text, digest text, req text, t text, p text, created text, expires text, fingerprint text, bundle text
) RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
    SELECT CASE WHEN body IS JSON OBJECT WITH UNIQUE KEYS THEN coalesce(
        writ_ledger.valid_approval_window(created,expires)
        AND (body::jsonb ->> 'context') = 'writ.approval-request-context.v1'
        AND (body::jsonb -> 'delegation_chain') = '"unavailable"'::jsonb
        AND NOT (body::jsonb ?| ARRAY['kernel_reference','recovery_lineage'])
        AND body::jsonb @> jsonb_build_object('request_id',req,'tenant_id',t,'project_id',p,
                'created_at',created,'expires_at',expires,'request_fingerprint',fingerprint,'policy_bundle_sha',bundle)
        AND digest = 'sha256:' || encode(sha256(convert_to(body,'UTF8')),'hex'), false)
    ELSE false END
$$;
COMMIT;
