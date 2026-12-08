-- Configure only behind the scoped deployment owner. The signer verification service
-- has a dedicated login and pinned public key. No application role owns these tables.
BEGIN;
CREATE TABLE writ_ledger.audit_retention_policy (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    policy_id text NOT NULL CHECK(length(policy_id) BETWEEN 1 AND 128),
    minimum_days integer NOT NULL CHECK(minimum_days > 0),
    hold_role regrole NOT NULL, verifier_role regrole NOT NULL,
    public_key_sha256 bytea NOT NULL CHECK(octet_length(public_key_sha256)=32),
    PRIMARY KEY(tenant,project), CHECK(hold_role <> verifier_role),
    FOREIGN KEY(tenant,project) REFERENCES writ_migration.writer_admission
);
CREATE TABLE writ_ledger.audit_hold_change (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, after_seq bigint NOT NULL,
    hold_id text COLLATE "C" NOT NULL CHECK(length(hold_id) BETWEEN 1 AND 128),
    revision bigint NOT NULL CHECK(revision>0), active boolean NOT NULL, actor name NOT NULL,
    PRIMARY KEY(tenant,project,after_seq,hold_id,revision),
    FOREIGN KEY(tenant,project,after_seq) REFERENCES writ_ledger.audit_segment
);
CREATE TABLE writ_ledger.audit_expiry_verification (
    statement_sha256 bytea PRIMARY KEY CHECK(octet_length(statement_sha256)=32),
    key_sha256 bytea NOT NULL CHECK(octet_length(key_sha256)=32),
    signature bytea NOT NULL CHECK(octet_length(signature)=64), verified_by regrole NOT NULL
);
CREATE TABLE writ_ledger.audit_tombstone (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, after_seq bigint NOT NULL,
    statement bytea NOT NULL, signature bytea NOT NULL, key_sha256 bytea NOT NULL,
    event_sequences bigint[] NOT NULL CHECK(cardinality(event_sequences) BETWEEN 1 AND 256),
    expired_by name NOT NULL, expired_at timestamptz NOT NULL,
    PRIMARY KEY(tenant,project,after_seq),
    FOREIGN KEY(tenant,project,after_seq) REFERENCES writ_ledger.audit_segment
);

-- All hold changes and expiry take the same scope row lock as audit publication.
CREATE FUNCTION writ_ledger.set_audit_hold(t text,p text,lo bigint,digest bytea,
        ident text,prior bigint,set_active boolean)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE last_change writ_ledger.audit_hold_change;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed'
       OR ident IS NULL OR length(ident) NOT BETWEEN 1 AND 128 OR prior IS NULL OR prior<0 OR set_active IS NULL THEN
        RAISE EXCEPTION 'invalid hold change'; END IF;
    PERFORM FROM writ_migration.writer_admission a JOIN writ_ledger.audit_retention_policy q USING(tenant,project)
        WHERE a.tenant=t AND a.project=p AND q.hold_role=session_user::regrole FOR UPDATE OF a FOR SHARE OF q;
    IF NOT FOUND THEN RAISE EXCEPTION 'hold owner unavailable' USING ERRCODE='42501'; END IF;
    PERFORM FROM writ_ledger.audit_segment WHERE tenant=t AND project=p AND after_sequence=lo AND segment_digest=digest;
    IF NOT FOUND THEN RAISE EXCEPTION 'segment unavailable'; END IF;
    SELECT * INTO last_change FROM writ_ledger.audit_hold_change h WHERE
        h.tenant=t AND h.project=p AND h.after_seq=lo AND h.hold_id=ident ORDER BY h.revision DESC LIMIT 1;
    IF last_change.revision=prior+1 AND last_change.active=set_active AND last_change.actor=session_user THEN
        RETURN last_change.revision;
    END IF;
    IF coalesce(last_change.revision,0)<>prior OR coalesce(last_change.active,false)=set_active OR
        EXISTS(SELECT FROM writ_ledger.audit_tombstone WHERE tenant=t AND project=p AND after_seq=lo)
    THEN RAISE EXCEPTION 'stale or expired hold target'; END IF;
    INSERT INTO writ_ledger.audit_hold_change VALUES(t,p,lo,ident,prior+1,set_active,session_user);
    RETURN prior+1;
END;
$$;

-- The returned UTF-8 bytes are the exact message for independent Ed25519 signing.
-- There is no caller-selected clock, age, verifier, public key, or hold list.
CREATE FUNCTION writ_ledger.expiry_message(t text,p text,lo bigint)
RETURNS bytea LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT convert_to(json_build_array('writ-pg-audit-expiry/1',t,p,lo,
        a.through_sequence,encode(a.segment_digest,'hex'),encode(a.previous_digest,'hex'),a.event_count,
        a.source_digest,a.staged_digest,a.closed_epoch,a.closed_by,a.latest_recorded_at_us,
        q.policy_id,q.minimum_days,encode(q.public_key_sha256,'hex'),q.verifier_role::oid,q.hold_role::oid,
        (SELECT count(*) FROM writ_ledger.audit_hold_change WHERE tenant=t AND project=p AND after_seq=lo)
    )::text,'UTF8')
    FROM writ_ledger.audit_segment a JOIN writ_ledger.audit_retention_policy q USING(tenant,project)
    WHERE a.tenant=t AND a.project=p AND a.after_sequence=lo
$$;

-- Only scoped custodian or verifier can obtain the exact signature input.
CREATE FUNCTION writ_ledger.audit_expiry_statement(t text,p text,lo bigint)
RETURNS bytea LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM writ_ledger.audit_segment_custodian
            WHERE tenant=t AND project=p AND login_role=session_user::regrole)
       AND NOT EXISTS(SELECT FROM writ_ledger.audit_retention_policy
            WHERE tenant=t AND project=p AND verifier_role=session_user::regrole)
    THEN RAISE EXCEPTION 'scope unavailable' USING ERRCODE='42501'; END IF;
    RETURN writ_ledger.expiry_message(t,p,lo);
END;
$$;

-- Only the admitted verification service calls this after checking the external
-- signature against its independently configured key and exact message.
CREATE FUNCTION writ_ledger.record_audit_expiry_verification(t text,p text,lo bigint,
        message bytea,key_hash bytea,sig bytea)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM FROM writ_ledger.audit_retention_policy q WHERE q.tenant=t AND q.project=p AND
        q.verifier_role=session_user::regrole AND q.public_key_sha256=key_hash FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'verifier unavailable' USING ERRCODE='42501'; END IF;
    IF message IS NULL OR writ_ledger.expiry_message(t,p,lo) IS DISTINCT FROM message
    THEN RAISE EXCEPTION 'signature statement changed'; END IF;
    INSERT INTO writ_ledger.audit_expiry_verification VALUES(sha256(message),key_hash,sig,session_user::regrole)
      ON CONFLICT(statement_sha256) DO NOTHING;
    PERFORM FROM writ_ledger.audit_expiry_verification WHERE statement_sha256=sha256(message)
        AND key_sha256=key_hash AND signature=sig AND verified_by=session_user::regrole;
    IF NOT FOUND THEN RAISE EXCEPTION 'conflicting signature verification'; END IF;
END;
$$;

CREATE FUNCTION writ_ledger.expire_audit_segment(t text,p text,s text,g text,e bigint,
        lo bigint,expected bytea,signed_message bytea)
RETURNS writ_ledger.audit_tombstone LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    segment writ_ledger.audit_segment;
    policy writ_ledger.audit_retention_policy;
    proof writ_ledger.audit_expiry_verification;
    tomb writ_ledger.audit_tombstone;
    original_sequences bigint[];
    changed bigint;
    n bigint;
BEGIN
    PERFORM writ_ledger.guard_audit_segment(t,p,s,g,e);
    SELECT * INTO STRICT policy FROM writ_ledger.audit_retention_policy WHERE tenant=t AND project=p FOR SHARE;
    IF session_user::regrole IN (policy.verifier_role,policy.hold_role) THEN
        RAISE EXCEPTION 'expiry roles must be separate' USING ERRCODE='42501'; END IF;
    SELECT * INTO STRICT segment FROM writ_ledger.audit_segment WHERE tenant=t AND project=p
        AND after_sequence=lo AND segment_digest=expected;
    SELECT * INTO tomb FROM writ_ledger.audit_tombstone WHERE tenant=t AND project=p AND after_seq=lo;
    IF FOUND THEN
        IF tomb.statement IS DISTINCT FROM signed_message THEN RAISE EXCEPTION 'tombstone differs'; END IF;
        RETURN tomb;
    END IF;
    IF signed_message IS NULL OR writ_ledger.expiry_message(t,p,lo) IS DISTINCT FROM signed_message
    THEN RAISE EXCEPTION 'expiry statement changed'; END IF;
    SELECT * INTO STRICT proof FROM writ_ledger.audit_expiry_verification
        WHERE statement_sha256=sha256(signed_message) AND verified_by=policy.verifier_role
          AND key_sha256=policy.public_key_sha256;
    IF EXISTS(SELECT FROM (SELECT DISTINCT ON(hold_id) active FROM writ_ledger.audit_hold_change
        WHERE tenant=t AND project=p AND after_seq=lo ORDER BY hold_id,revision DESC) latest WHERE latest.active)
    THEN RAISE EXCEPTION 'segment held'; END IF;
    -- Both recorded event time and the independently governed monotonic floor must cover retention.
    SELECT floor_s INTO STRICT n FROM writ_ledger.time_floor WHERE tenant=t AND project=p;
    IF segment.latest_recorded_at_us IS NULL OR least(n::numeric*1000000,extract(epoch FROM clock_timestamp())*1000000)
      < segment.latest_recorded_at_us::numeric + policy.minimum_days::numeric * 86400000000
    THEN RAISE EXCEPTION 'segment within retention'; END IF;
    PERFORM writ_ledger.close_audit_segment(t,p,s,g,e,lo,segment.previous_digest);
    -- Only plain scoped refusals are eligible. Detailed failure, approval,
    -- decision, delegation, clock and global ordering evidence survive.
    IF EXISTS(SELECT FROM writ_ledger.audit_event a WHERE a.tenant=t AND a.project=p AND
        a.sequence>lo AND a.sequence<=segment.through_sequence AND (a.event_class<>'refusal' OR
        EXISTS(SELECT FROM writ_ledger.failure_record f WHERE f.audit_seq=a.sequence)))
    THEN RAISE EXCEPTION 'protected event in segment'; END IF;
    SELECT array_agg(sequence ORDER BY sequence) INTO original_sequences FROM writ_ledger.audit_event
        WHERE tenant=t AND project=p AND sequence>lo AND sequence<=segment.through_sequence;
    INSERT INTO writ_ledger.audit_tombstone VALUES(t,p,lo,signed_message,proof.signature,
        proof.key_sha256,original_sequences,session_user,clock_timestamp()) RETURNING * INTO STRICT tomb;
    DELETE FROM writ_ledger.audit_event WHERE tenant=t AND project=p AND sequence>lo
        AND sequence<=segment.through_sequence;
    GET DIAGNOSTICS changed=ROW_COUNT;
    IF changed<>segment.event_count THEN RAISE EXCEPTION 'audit segment changed'; END IF;
    RETURN tomb;
END;
$$;

-- Read the committed bytes after an uncertain response or signer rotation.
CREATE FUNCTION writ_ledger.read_audit_tombstone(t text,p text,s text,g text,e bigint,
        lo bigint,expected bytea)
RETURNS writ_ledger.audit_tombstone LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE tomb writ_ledger.audit_tombstone;
BEGIN
    PERFORM writ_ledger.guard_audit_segment(t,p,s,g,e);
    SELECT x.* INTO STRICT tomb FROM writ_ledger.audit_tombstone x JOIN writ_ledger.audit_segment a
      ON x.tenant=a.tenant AND x.project=a.project AND x.after_seq=a.after_sequence
      WHERE x.tenant=t AND x.project=p AND x.after_seq=lo AND a.segment_digest=expected;
    RETURN tomb;
END;
$$;

REVOKE ALL ON FUNCTION writ_ledger.set_audit_hold(text,text,bigint,bytea,text,bigint,boolean),
    writ_ledger.expiry_message(text,text,bigint), writ_ledger.audit_expiry_statement(text,text,bigint),
    writ_ledger.record_audit_expiry_verification(text,text,bigint,bytea,bytea,bytea),
    writ_ledger.expire_audit_segment(text,text,text,text,bigint,bigint,bytea,bytea),
    writ_ledger.read_audit_tombstone(text,text,text,text,bigint,bigint,bytea) FROM PUBLIC;
COMMIT;
