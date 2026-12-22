-- Read only the source tables locked and reverified by the archive converter.
CREATE TEMP VIEW revoked_target AS
    SELECT 'subject' AS kind,
           'subject:' || octet_length(issuer)::text || ':' || issuer || ':' || subject AS target,
           '*'::text AS tenant, '*'::text AS project, revoked_at AS marked_at
      FROM pg_temp.subjects WHERE revoked_at IS NOT NULL
    UNION ALL SELECT 'credential', 'credential:' || credential_id, '*', '*', NULL
      FROM pg_temp.credentials WHERE status = 'revoked'
    UNION ALL SELECT 'role', 'role:' || assignment_id, tenant_id, project_id, revoked_at
      FROM pg_temp.role_assignments WHERE revoked_at IS NOT NULL
    UNION ALL SELECT 'signoff', 'signoff:' || signoff_id, tenant_id, project_id, NULL
      FROM pg_temp.signoffs
    UNION ALL SELECT 'grant', 'grant:' || g.label,
        CASE WHEN a.label IS NULL THEN '*' ELSE req.tenant_id END,
        CASE WHEN a.label IS NULL THEN '*' ELSE req.project_id END, NULL
      FROM pg_temp.grants g LEFT JOIN pg_temp.approval_grants a USING (label)
      LEFT JOIN pg_temp.approval_requests req ON req.request_id = a.request_id;

CREATE TEMP TABLE staged_revocation (
    source_seq bigint PRIMARY KEY CHECK (source_seq > 0),
    source_ledger_seq bigint NOT NULL UNIQUE CHECK (source_ledger_seq > 0),
    source_event_seq bigint NOT NULL UNIQUE CHECK (source_event_seq > 0),
    target_kind text NOT NULL, target_id text NOT NULL,
    tenant text NOT NULL, project text NOT NULL,
    actor_issuer text NOT NULL, actor_subject text NOT NULL,
    credential_id text NOT NULL, channel text NOT NULL CHECK (channel <> ''),
    effective text NOT NULL, reason text NOT NULL, use_state text NOT NULL,
    challenge_id text NOT NULL UNIQUE, operation text NOT NULL,
    challenge_digest text NOT NULL, context_fingerprint text NOT NULL,
    UNIQUE (target_kind,target_id)
) ON COMMIT DROP;

INSERT INTO pg_temp.staged_revocation
SELECT r.seq,r.ledger_seq,v.seq,r.target_kind,r.target_id,c.tenant_id,c.project_id,
       r.by_issuer,r.by_subject,v.credential_id,v.channel,r.at,r.reason,r.use_state,
       c.challenge_id,c.operation,c.challenge_digest,c.context_fingerprint
FROM pg_temp.revocations r JOIN pg_temp.revoked_target t ON (t.kind,t.target)=(r.target_kind,r.target_id)
JOIN pg_temp.ledger_sequence l ON l.seq=r.ledger_seq AND l.reference=r.challenge_id
JOIN pg_temp.challenges c ON c.challenge_id=r.challenge_id AND c.status='consumed'
JOIN pg_temp.approval_events v ON v.challenge_id=c.challenge_id AND v.ledger_seq=l.seq
JOIN pg_temp.credentials actor ON actor.credential_id=v.credential_id
JOIN pg_temp.subjects human ON (human.issuer,human.subject)=(actor.issuer,actor.subject) AND human.kind='human'
WHERE (c.issuer,c.subject)=(r.by_issuer,r.by_subject)
  AND (v.actor_issuer,v.actor_subject)=(r.by_issuer,r.by_subject)
  AND (actor.issuer,actor.subject)=(r.by_issuer,r.by_subject)
  AND (c.tenant_id,c.project_id)=(t.tenant,t.project)
  AND (v.tenant_id,v.project_id,v.target_id,v.at)=(t.tenant,t.project,c.target_id,r.at)
  AND (t.marked_at IS NULL OR t.marked_at=r.at)
  AND c.policy_bundle_sha='none' AND c.revision=0 AND c.verdict=v.kind
  AND c.allowed_credentials IS JSON ARRAY AND c.allowed_credentials::jsonb @> jsonb_build_array(v.credential_id)
  AND writ_ledger.approval_instant(c.issued_at) <= writ_ledger.approval_instant(r.at)
  AND writ_ledger.approval_instant(r.at) < writ_ledger.approval_instant(c.expires_at)
  AND v.provenance_version='writ-provenance-2' AND v.request_fingerprint IS NULL AND v.policy_bundle_sha IS NULL
  AND ((c.operation='revoke' AND c.target_id=r.target_id AND l.kind='revocation' AND v.kind='revoked')
    OR (r.target_kind='role' AND c.operation='role_change' AND c.target_id='role-revoke:' || substr(r.target_id,6)
        AND l.kind='administration' AND v.kind='role_changed' AND r.use_state='not_applicable'));

DO $$
BEGIN
    IF (SELECT count(*) FROM pg_temp.staged_revocation) <> (SELECT count(*) FROM pg_temp.revocations)
       OR EXISTS (SELECT FROM pg_temp.approval_events v LEFT JOIN pg_temp.staged_revocation r
                   ON r.source_event_seq=v.seq WHERE r.source_seq IS NULL AND (v.kind='revoked'
                     OR (v.kind='role_changed' AND starts_with(v.target_id,'role-revoke:'))))
       OR EXISTS (SELECT FROM pg_temp.challenges c LEFT JOIN pg_temp.staged_revocation r USING (challenge_id)
                   WHERE r.source_seq IS NULL AND c.status='consumed' AND (c.operation='revoke'
                     OR (c.operation='role_change' AND starts_with(c.target_id,'role-revoke:')))) THEN
        RAISE EXCEPTION 'source revocation provenance differs';
    END IF;
END;
$$;
