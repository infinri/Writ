-- Target-owned ordinary approvals, using only the scoped broker's persisted time floor.
BEGIN;
CREATE TABLE writ_ledger.approval_expiry_event (
    request_id text COLLATE "C" PRIMARY KEY REFERENCES writ_ledger.approval_request,
    audit_seq bigint NOT NULL UNIQUE REFERENCES writ_ledger.audit_event (sequence),
    floor_s bigint NOT NULL, floor_ns integer NOT NULL CHECK (floor_ns BETWEEN 0 AND 999999999)
);

-- Convert the kernel's canonical UTC spelling to integer nanoseconds without
-- PostgreSQL's microsecond rounding. Its year 0000 is PostgreSQL's 1 BC.
CREATE FUNCTION writ_ledger.approval_instant(body text)
RETURNS numeric LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
DECLARE
    part text[];
    day date;
BEGIN
    part := regexp_match(body,
        '^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{0,8}[1-9]))?Z$');
    IF part IS NULL OR part[4]::int > 23 OR part[5]::int > 59 OR part[6]::int > 59 THEN
        RAISE EXCEPTION 'invalid canonical approval timestamp' USING ERRCODE='22007';
    END IF;
    day := make_date(CASE WHEN part[1]='0000' THEN -1 ELSE part[1]::int END, part[2]::int, part[3]::int);
    RETURN ((day - DATE '1970-01-01')::numeric * 86400
         + part[4]::int*3600 + part[5]::int*60 + part[6]::int)*1000000000
         + rpad(coalesce(part[7],''),9,'0')::int;
END;
$$;

CREATE FUNCTION writ_ledger.expire_pending_approvals(
    t text,p text,s text,g text,e bigint,observed text
) RETURNS TABLE (epoch bigint, expired bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    floor writ_ledger.time_floor;
    cutoff numeric;
    candidate record;
    event_seq bigint;
BEGIN
    epoch := writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch IS NULL OR epoch IS DISTINCT FROM e THEN RETURN NEXT; RETURN; END IF;
    IF NOT has_function_privilege(session_user,
        'writ_ledger.record_approval_request(text,text,text,text,bigint,text,text,text,text,text,text,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'ordinary approval writer required' USING ERRCODE='42501';
    END IF;
    SELECT f.* INTO floor FROM writ_ledger.time_floor f WHERE f.tenant=t AND f.project=p;
    cutoff := writ_ledger.approval_instant(observed);
    -- A previously persisted observation remains a valid lower bound when
    -- another worker advanced the floor before this transaction acquired it.
    IF cutoff IS NULL OR floor.floor_s IS NULL OR cutoff > floor.floor_s::numeric*1000000000 + floor.floor_ns THEN
        RAISE EXCEPTION 'approval expiry requires a persisted trusted time' USING ERRCODE='23514';
    END IF;
    expired := 0;
    FOR candidate IN
        SELECT r.request_id, r.expires_at
        FROM writ_ledger.approval_request r JOIN writ_ledger.approval_request_event v USING (request_id)
        WHERE r.tenant=t AND r.project=p AND r.status='pending'
          AND writ_ledger.is_ordinary_approval_context(r.context,r.context_fingerprint,r.request_id,
              r.tenant,r.project,r.created_at,r.expires_at,v.request_fingerprint,v.policy_bundle_sha)
        ORDER BY r.request_id
    LOOP
        IF writ_ledger.approval_instant(candidate.expires_at) > cutoff THEN CONTINUE; END IF;
        UPDATE writ_ledger.approval_request r SET status='expired' WHERE r.request_id=candidate.request_id
            AND r.tenant=t AND r.project=p AND r.status='pending';
        IF NOT FOUND THEN RAISE EXCEPTION 'approval expiry did not persist'; END IF;
        INSERT INTO writ_ledger.audit_event (tenant,project,epoch,event_class,code,effective)
            VALUES (t,p,e,'approval','expired',observed) RETURNING sequence INTO STRICT event_seq;
        INSERT INTO writ_ledger.approval_expiry_event VALUES (candidate.request_id,event_seq,floor.floor_s,floor.floor_ns);
        IF NOT FOUND THEN RAISE EXCEPTION 'approval expiry event did not persist'; END IF;
        expired := expired+1;
    END LOOP;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.approval_instant(text),
    writ_ledger.expire_pending_approvals(text,text,text,text,bigint,text) FROM PUBLIC;
COMMIT;
