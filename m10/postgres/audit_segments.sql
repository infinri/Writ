-- Close bounded ranges of the scoped broker audit stream after approval_requests.sql.
BEGIN;
-- Old records have no database observation time. Keep that uncertainty.
ALTER TABLE writ_ledger.audit_event ADD COLUMN recorded_at_us bigint;
ALTER TABLE writ_ledger.audit_event ALTER COLUMN recorded_at_us SET DEFAULT
    ((extract(epoch FROM clock_timestamp()) * 1000000)::bigint);

CREATE TABLE writ_ledger.audit_segment_custodian (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, login_role regrole NOT NULL,
    PRIMARY KEY (tenant, project, login_role),
    FOREIGN KEY (tenant, project, login_role) REFERENCES writ_ledger.scope_role
);
CREATE TABLE writ_ledger.audit_segment (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    after_sequence bigint NOT NULL CHECK (after_sequence >= 0),
    through_sequence bigint NOT NULL CHECK (through_sequence > after_sequence),
    previous_digest bytea NOT NULL CHECK (octet_length(previous_digest) = 32),
    segment_digest bytea NOT NULL CHECK (octet_length(segment_digest) = 32),
    event_count integer NOT NULL CHECK (event_count BETWEEN 1 AND 256),
    -- NULL means one or more records predate database timestamp collection.
    latest_recorded_at_us bigint,
    source_digest text NOT NULL, staged_digest text NOT NULL,
    closed_epoch bigint NOT NULL, closed_by name NOT NULL,
    PRIMARY KEY (tenant, project, after_sequence),
    UNIQUE (tenant, project, through_sequence),
    FOREIGN KEY (tenant, project) REFERENCES writ_migration.writer_admission
);

-- Internal. The exact stored audit row and its immutable creation/failure detail
-- are committed together. Request status, which can subsequently change, is excluded.
CREATE FUNCTION writ_ledger.audit_segment_events(t text, p text, lo bigint, hi bigint)
RETURNS TABLE (seq bigint, recorded_at bigint, payload bytea)
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT a.sequence, a.recorded_at_us, convert_to(json_build_array(
        a.sequence, a.tenant, a.project, a.epoch, a.event_class, a.code,
        a.effective, a.wall, a.floor, a.operator_id, a.recorded_at_us,
        CASE WHEN f.audit_seq IS NOT NULL THEN json_build_array(
            f.transaction_name, f.stage, f.category, f.code, f.progress,
            f.possible_progress, f.outcome_unknown) END,
        CASE WHEN r.audit_seq IS NOT NULL THEN json_build_array(
            r.request_id, r.request_fingerprint, r.policy_bundle_sha, r.provenance_version) END
    )::text, 'UTF8')
    FROM writ_ledger.audit_event a
    LEFT JOIN writ_ledger.failure_record f ON f.audit_seq = a.sequence
    LEFT JOIN writ_ledger.approval_request_event r ON r.audit_seq = a.sequence
    WHERE a.tenant=t AND a.project=p AND a.sequence>lo AND (hi IS NULL OR a.sequence<=hi)
    ORDER BY a.sequence LIMIT 257;
$$;

CREATE FUNCTION writ_ledger.guard_audit_segment(t text,p text,s text,g text,e bigint)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed'
       OR e IS NULL THEN RAISE EXCEPTION 'invalid audit segment request'; END IF;
    -- Every supported writer acquires this same scope lock before allocating sequence IDs.
    IF writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e THEN
        RAISE EXCEPTION 'audit scope unavailable' USING ERRCODE='42501';
    END IF;
    PERFORM FROM writ_ledger.audit_segment_custodian c WHERE c.tenant=t AND c.project=p
        AND c.login_role::oid=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=session_user) FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'audit scope unavailable' USING ERRCODE='42501'; END IF;
END;
$$;

CREATE FUNCTION writ_ledger.close_audit_segment(t text, p text, s text, g text, e bigint,
                                               after_seq bigint, previous bytea)
RETURNS writ_ledger.audit_segment
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    segment writ_ledger.audit_segment;
    head writ_ledger.audit_segment;
    item record;
    chain bytea;
    missing_time boolean := false;
    replay boolean;
BEGIN
    PERFORM writ_ledger.guard_audit_segment(t,p,s,g,e);
    IF after_seq IS NULL OR after_seq < 0 OR previous IS NULL OR octet_length(previous) <> 32 THEN
        RAISE EXCEPTION 'invalid audit predecessor'; END IF;

    SELECT a.* INTO segment FROM writ_ledger.audit_segment a
        WHERE a.tenant=t AND a.project=p AND a.after_sequence=after_seq;
    replay := FOUND;
    IF replay THEN
        IF segment.previous_digest <> previous THEN RAISE EXCEPTION 'audit predecessor differs'; END IF;
    ELSE
        SELECT a.* INTO head FROM writ_ledger.audit_segment a WHERE a.tenant=t AND a.project=p
            ORDER BY a.through_sequence DESC LIMIT 1;
        IF after_seq <> coalesce(head.through_sequence,0)
           OR previous <> coalesce(head.segment_digest,decode(repeat('00',32),'hex')) THEN
            RAISE EXCEPTION 'audit predecessor differs';
        END IF;
    END IF;

    IF NOT replay THEN
        segment.closed_by := session_user;
        segment.closed_epoch := e;
        segment.source_digest := s;
        segment.staged_digest := g;
    END IF;
    -- These JSON array bytes and each event use UTF-8. Every event hash is fixed width.
    chain := sha256(previous || convert_to(json_build_array(
        'writ-pg-audit/1',t,p,after_seq,segment.source_digest,segment.staged_digest,
        segment.closed_epoch,segment.closed_by)::text,'UTF8'));
    head.event_count := 0;
    head.through_sequence := after_seq;
    head.latest_recorded_at_us := NULL;
    FOR item IN SELECT * FROM writ_ledger.audit_segment_events(t,p,after_seq,segment.through_sequence)
                ORDER BY seq LOOP
        IF head.event_count = 256 THEN
            IF replay THEN RAISE EXCEPTION 'closed audit range changed'; END IF;
            EXIT;
        END IF;
        chain := sha256(chain || sha256(item.payload));
        head.through_sequence := item.seq;
        head.event_count := head.event_count + 1;
        head.latest_recorded_at_us := greatest(head.latest_recorded_at_us,item.recorded_at);
        missing_time := missing_time OR item.recorded_at IS NULL;
    END LOOP;
    IF missing_time THEN head.latest_recorded_at_us := NULL; END IF;
    IF replay THEN
        IF (chain,head.through_sequence,head.event_count,head.latest_recorded_at_us) IS DISTINCT FROM
           (segment.segment_digest,segment.through_sequence,segment.event_count,segment.latest_recorded_at_us)
        THEN RAISE EXCEPTION 'closed audit range changed'; END IF;
        RETURN segment;
    END IF;
    IF head.event_count = 0 THEN RETURN NULL; END IF;
    INSERT INTO writ_ledger.audit_segment VALUES
        (t,p,after_seq,head.through_sequence,previous,chain,head.event_count,head.latest_recorded_at_us,s,g,e,session_user)
        RETURNING * INTO STRICT segment;
    RETURN segment;
END;
$$;

-- Bounded export for independent archives. Refuse an unclosed or changed range.
CREATE FUNCTION writ_ledger.read_audit_segment(t text,p text,s text,g text,e bigint,
                                              after_seq bigint, expected bytea)
RETURNS TABLE (seq bigint,payload bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE segment writ_ledger.audit_segment;
BEGIN
    PERFORM writ_ledger.guard_audit_segment(t,p,s,g,e);
    SELECT a.* INTO STRICT segment FROM writ_ledger.audit_segment a WHERE
        a.tenant=t AND a.project=p AND a.after_sequence=after_seq AND a.segment_digest=expected;
    PERFORM writ_ledger.close_audit_segment(t,p,s,g,e,after_seq,segment.previous_digest);
    RETURN QUERY SELECT v.seq,v.payload FROM
        writ_ledger.audit_segment_events(t,p,after_seq,segment.through_sequence) v ORDER BY v.seq;
END;
$$;

REVOKE ALL ON FUNCTION writ_ledger.guard_audit_segment(text,text,text,text,bigint),
    writ_ledger.read_audit_segment(text,text,text,text,bigint,bigint,bytea),
    writ_ledger.audit_segment_events(text,text,bigint,bigint),
    writ_ledger.close_audit_segment(text,text,text,text,bigint,bigint,bytea) FROM PUBLIC;
COMMIT;
