-- Execute only inside the same full-readback transaction as receipt conversion.
-- The source event sequence stays distinct from the target audit sequence,
-- which the eventual target installer must allocate and reconcile.
CREATE TEMP TABLE staged_approval_request
    (LIKE writ_ledger.approval_request INCLUDING CONSTRAINTS INCLUDING INDEXES)
    ON COMMIT DROP;

INSERT INTO pg_temp.staged_approval_request
    (request_id, tenant, project, context, context_fingerprint, created_at, expires_at, status)
SELECT request_id, tenant_id, project_id, context, context_fingerprint, created_at, expires_at, status
FROM pg_temp.approval_requests;

CREATE TEMP TABLE staged_request_creation (
    source_seq bigint PRIMARY KEY CHECK (source_seq > 0),
    request_id text COLLATE "C" NOT NULL UNIQUE REFERENCES pg_temp.staged_approval_request,
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    effective text NOT NULL,
    request_fingerprint text NOT NULL CHECK (request_fingerprint <> ''),
    policy_bundle_sha text NOT NULL CHECK (policy_bundle_sha <> ''),
    provenance_version text NOT NULL CHECK (provenance_version = 'writ-provenance-2')
) ON COMMIT DROP;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_temp.approval_events WHERE kind = 'request_created'
               AND (actor_issuer IS NOT NULL OR actor_subject IS NOT NULL OR credential_id IS NOT NULL
                    OR channel IS NOT NULL OR challenge_id IS NOT NULL OR ledger_seq IS NOT NULL)) THEN
        RAISE EXCEPTION 'unexpected authority on source request creation';
    END IF;
    INSERT INTO pg_temp.staged_request_creation
        SELECT seq, target_id, tenant_id, project_id, at, request_fingerprint, policy_bundle_sha, provenance_version
        FROM pg_temp.approval_events WHERE kind = 'request_created';

    IF EXISTS (
        SELECT FROM pg_temp.staged_approval_request r
        LEFT JOIN pg_temp.staged_request_creation e ON e.request_id = r.request_id
        WHERE e.request_id IS NULL OR (e.tenant, e.project, e.effective) IS DISTINCT FROM
                                       (r.tenant, r.project, r.created_at)
           OR r.context_fingerprint IS DISTINCT FROM 'sha256:' || encode(sha256(convert_to(r.context,'UTF8')), 'hex')
           OR r.context IS NOT JSON OBJECT WITH UNIQUE KEYS
           OR NOT (r.context::jsonb @> jsonb_build_object(
               'context','writ.approval-request-context.v1','request_id',r.request_id,
               'tenant_id',r.tenant,'project_id',r.project,'created_at',r.created_at,'expires_at',r.expires_at,
               'request_fingerprint',e.request_fingerprint,'policy_bundle_sha',e.policy_bundle_sha))
    ) THEN
        RAISE EXCEPTION 'source approval request and creation binding differ';
    END IF;
END;
$$;
