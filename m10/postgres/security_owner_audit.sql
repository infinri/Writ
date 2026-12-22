-- Extend the existing bounded, custodian-authorized audit chain with source-bound enterprise facts.
BEGIN;
ALTER TABLE writ_ledger.audit_event DROP CONSTRAINT audit_event_event_class_check,
    ADD CONSTRAINT audit_event_event_class_check CHECK (event_class IN ('refusal','clock','approval','security'));

-- A global material registration from an older schema has no recorded admitting scope.
ALTER TABLE writ_ledger.key_registry
    ADD COLUMN admitted_tenant text COLLATE "C", ADD COLUMN admitted_project text COLLATE "C",
    ADD COLUMN admitted_epoch bigint, ADD COLUMN admitted_by name,
    ADD CHECK (num_nonnulls(admitted_tenant,admitted_project,admitted_epoch,admitted_by) IN (0,4)),
    ADD FOREIGN KEY(admitted_tenant,admitted_project) REFERENCES writ_migration.writer_admission;
CREATE OR REPLACE FUNCTION writ_ledger.admit_key(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_id text, p_purpose text, p_material text
) RETURNS TABLE (epoch bigint, outcome text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    prior writ_ledger.key_registry;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'key authority requires current committed state';
    END IF;
    epoch := writ_ledger.current_epoch(p_tenant,p_project,p_source,p_staged,true);
    IF epoch = p_epoch THEN
        LOCK TABLE writ_ledger.key_registry IN SHARE ROW EXCLUSIVE MODE;
        IF EXISTS (SELECT FROM writ_ledger.key_revocation WHERE key_id = p_id OR material_digest = p_material) THEN
            outcome := 'revoked';
        ELSE
            SELECT * INTO prior FROM writ_ledger.key_registry WHERE key_id = p_id;
            IF FOUND THEN
                outcome := CASE WHEN prior.purpose = p_purpose AND prior.material_digest = p_material
                                THEN 'admitted' ELSE 'id_conflict' END;
            ELSIF EXISTS (SELECT FROM writ_ledger.key_registry WHERE material_digest = p_material) THEN
                outcome := 'material_conflict';
            ELSIF p_purpose IS DISTINCT FROM split_part(p_id,'/',1) THEN
                outcome := 'id_conflict';
            ELSE
                INSERT INTO writ_ledger.key_registry(key_id,purpose,material_digest,admitted_tenant,admitted_project,
                    admitted_epoch,admitted_by) VALUES (p_id,p_purpose,p_material,p_tenant,p_project,p_epoch,session_user);
                IF NOT FOUND THEN RAISE EXCEPTION 'key admission did not persist'; END IF;
                outcome := 'admitted';
            END IF;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;

-- The opaque token, nonce, credential, raw external identities, enrollment links
-- and free-text reasons never enter the exported payload. Commit sensitive source
-- facts as separate fixed-width digests. An enrollment and its withdrawal remain
-- separate facts when the owner updates its row.
CREATE VIEW writ_ledger.enterprise_audit_facts(tenant,project,kind,source_id,epoch,actor,detail) AS
SELECT tenant,project,'enrollment',enrollment::text,enrolled_epoch,enrolled_by,
    jsonb_build_object('permission',permission,'identity_sha256',
        encode(sha256(convert_to(jsonb_build_array(issuer,subject_id,credential)::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_enrollment
UNION ALL
SELECT tenant,project,'enrollment_withdrawn',enrollment::text,revoked_epoch,revoked_by,
    jsonb_build_object('enrollment',enrollment)
    FROM writ_ledger.enterprise_enrollment WHERE revoked_epoch IS NOT NULL
UNION ALL
SELECT a.tenant,a.project,'enrollment_links',l.enrollment::text,l.epoch,l.recorded_by,
    jsonb_build_object('links_sha256',encode(sha256(convert_to(l.linked::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_enrollment_links l JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
UNION ALL
SELECT a.tenant,a.project,'challenge_issued',c.operation::text,c.issued_epoch,NULL::name,
    jsonb_build_object('enrollment',c.enrollment,'request',c.request_id,'request_digest',c.request_digest,
        'issued_ns',c.issued_ns,'profile_sha256',encode(sha256(convert_to(jsonb_build_array(
        c.issuer,c.audience,c.verifier::oid,c.acr,c.amr,c.max_age_seconds)::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_challenge c JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
    JOIN writ_ledger.approval_request r ON (r.request_id,r.tenant,r.project,r.context_fingerprint)
        =(c.request_id,a.tenant,a.project,c.request_digest)
UNION ALL
SELECT a.tenant,a.project,'challenge_verified',c.operation::text,c.issued_epoch,c.verified_by,
    jsonb_build_object('enrollment',c.enrollment,'request',c.request_id,'verified_ns',c.verified_ns,
        'proof_sha256',encode(sha256(convert_to(jsonb_build_array(c.token_digest,c.auth_time,
        c.token_expires,c.verified_amr)::text,'UTF8')),'hex'))
    FROM writ_ledger.enterprise_challenge c JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
    JOIN writ_ledger.approval_request r ON (r.request_id,r.tenant,r.project,r.context_fingerprint)
        =(c.request_id,a.tenant,a.project,c.request_digest) WHERE c.verified_by IS NOT NULL
UNION ALL
SELECT a.tenant,a.project,'review_intent',v.operation::text,c.issued_epoch,NULL::name,
    jsonb_build_object('request',c.request_id,'enrollment',c.enrollment,'intent',v.verdict)
    FROM writ_ledger.enterprise_review v JOIN writ_ledger.enterprise_challenge c USING(operation)
    JOIN writ_ledger.enterprise_enrollment a USING(enrollment)
    JOIN writ_ledger.approval_request r ON (r.request_id,r.tenant,r.project,r.context_fingerprint)
        =(c.request_id,a.tenant,a.project,c.request_digest)
UNION ALL
SELECT admitted_tenant,admitted_project,'key_admitted',key_id,admitted_epoch,admitted_by,
    jsonb_build_object('purpose',purpose,'material_digest',material_digest)
    FROM writ_ledger.key_registry WHERE admitted_tenant IS NOT NULL
UNION ALL
SELECT tenant,project,'key_revoked',sequence::text,epoch,recorded_by,
    jsonb_build_object('key_id',key_id,'scope',scope,'purpose',purpose,'material_digest',material_digest,
        'revoked_at',revoked_at,'actor_sha256',encode(sha256(convert_to(actor,'UTF8')),'hex'),
        'reason_sha256',encode(sha256(convert_to(reason,'UTF8')),'hex'))
    FROM writ_ledger.key_revocation;

CREATE TABLE writ_ledger.enterprise_audit_anchor(
    audit_seq bigint PRIMARY KEY REFERENCES writ_ledger.audit_event(sequence),
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, kind text NOT NULL,
    source_id text COLLATE "C" NOT NULL, commitment bytea NOT NULL CHECK(octet_length(commitment)=32),
    historical boolean NOT NULL, UNIQUE(tenant,project,kind,source_id)
);
CREATE FUNCTION writ_ledger.enterprise_audit_bytes(f writ_ledger.enterprise_audit_facts, historical boolean)
RETURNS bytea LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT convert_to(jsonb_build_array('writ-enterprise-security-fact/1',f.tenant,f.project,
        f.kind,f.source_id,f.epoch,f.actor,f.detail,historical)::text,'UTF8');
$$;
CREATE FUNCTION writ_ledger.anchor_enterprise_fact(f writ_ledger.enterprise_audit_facts, historical boolean)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE old writ_ledger.enterprise_audit_anchor; seq bigint; content bytea;
BEGIN
    SELECT * INTO old FROM writ_ledger.enterprise_audit_anchor a WHERE (a.tenant,a.project,a.kind,a.source_id)=
        (f.tenant,f.project,f.kind,f.source_id);
    IF FOUND THEN
        IF old.commitment<>sha256(writ_ledger.enterprise_audit_bytes(f,old.historical)) THEN
            RAISE EXCEPTION 'existing owner fact changed';
        END IF;
        RETURN;
    END IF;
    content:=writ_ledger.enterprise_audit_bytes(f,historical);
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,operator_id,recorded_at_us)
        VALUES(f.tenant,f.project,f.epoch,'security',f.kind,f.actor,
            CASE WHEN NOT historical THEN (extract(epoch FROM clock_timestamp())*1000000)::bigint END)
        RETURNING sequence INTO STRICT seq;
    INSERT INTO writ_ledger.enterprise_audit_anchor VALUES(seq,f.tenant,f.project,f.kind,f.source_id,sha256(content),historical);
    IF NOT FOUND THEN RAISE EXCEPTION 'owner fact was not anchored'; END IF;
END;
$$;
CREATE FUNCTION writ_ledger.capture_enterprise_fact() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE f writ_ledger.enterprise_audit_facts; ident text; observed integer:=0;
BEGIN
    ident:=to_jsonb(NEW)->>TG_ARGV[0];
    FOR f IN SELECT * FROM writ_ledger.enterprise_audit_facts v
        WHERE v.kind=ANY(TG_ARGV[1]::text[]) AND v.source_id=ident
    LOOP
        PERFORM writ_ledger.anchor_enterprise_fact(f,false);
        observed:=observed+1;
    END LOOP;
    IF observed=0 THEN RAISE EXCEPTION 'missing scoped enterprise source'; END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER audit_enrollment AFTER INSERT OR UPDATE ON writ_ledger.enterprise_enrollment
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('enrollment','{enrollment,enrollment_withdrawn}');
CREATE TRIGGER audit_enrollment_links AFTER INSERT OR UPDATE ON writ_ledger.enterprise_enrollment_links
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('enrollment','{enrollment_links}');
CREATE TRIGGER audit_challenge AFTER INSERT OR UPDATE ON writ_ledger.enterprise_challenge
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('operation','{challenge_issued,challenge_verified}');
CREATE TRIGGER audit_review_intent AFTER INSERT OR UPDATE ON writ_ledger.enterprise_review
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('operation','{review_intent}');
CREATE TRIGGER audit_key_admission AFTER INSERT ON writ_ledger.key_registry FOR EACH ROW
    WHEN (NEW.admitted_tenant IS NOT NULL)
    EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('key_id','{key_admitted}');
CREATE TRIGGER audit_key_revocation AFTER INSERT ON writ_ledger.key_revocation
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.capture_enterprise_fact('sequence','{key_revoked}');

-- Migration observes existing evidence without giving it an invented original
-- recording time or inter-owner order. Supported writers update their scope's
-- admission row before allocating any new security audit sequence.
DO $$
DECLARE f writ_ledger.enterprise_audit_facts;
BEGIN
    FOR f IN SELECT * FROM writ_ledger.enterprise_audit_facts ORDER BY tenant,project,kind,source_id LOOP
        PERFORM writ_ledger.anchor_enterprise_fact(f,true);
    END LOOP;
END;
$$;

CREATE FUNCTION writ_ledger.read_enterprise_fact(seq bigint) RETURNS bytea
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE fact bytea; prior bytea;
BEGIN
    SELECT writ_ledger.enterprise_audit_bytes(v,a.historical),a.commitment INTO STRICT fact,prior
        FROM writ_ledger.enterprise_audit_anchor a JOIN writ_ledger.enterprise_audit_facts v
        USING(tenant,project,kind,source_id) JOIN writ_ledger.audit_event evt ON
            (evt.sequence,evt.tenant,evt.project,evt.epoch,evt.code)=(a.audit_seq,v.tenant,v.project,v.epoch,v.kind)
        WHERE a.audit_seq=seq AND evt.operator_id IS NOT DISTINCT FROM v.actor::text;
    IF sha256(fact)<>prior THEN RAISE EXCEPTION 'security source commitment differs'; END IF;
    RETURN fact;
END;
$$;
CREATE OR REPLACE FUNCTION writ_ledger.audit_segment_events(t text, p text, lo bigint, hi bigint)
RETURNS TABLE (seq bigint, recorded_at bigint, payload bytea)
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT a.sequence, a.recorded_at_us, CASE WHEN a.event_class='security' THEN
        convert_to(json_build_array(a.sequence,a.recorded_at_us,
            convert_from(writ_ledger.read_enterprise_fact(a.sequence),'UTF8')::json)::text,'UTF8')
    ELSE convert_to(json_build_array(
        a.sequence, a.tenant, a.project, a.epoch, a.event_class, a.code,
        a.effective, a.wall, a.floor, a.operator_id, a.recorded_at_us,
        CASE WHEN f.audit_seq IS NOT NULL THEN json_build_array(
            f.transaction_name, f.stage, f.category, f.code, f.progress,
            f.possible_progress, f.outcome_unknown) END,
        CASE WHEN r.audit_seq IS NOT NULL THEN json_build_array(
            r.request_id, r.request_fingerprint, r.policy_bundle_sha, r.provenance_version) END
    )::text, 'UTF8') END
    FROM writ_ledger.audit_event a
    LEFT JOIN writ_ledger.failure_record f ON f.audit_seq = a.sequence
    LEFT JOIN writ_ledger.approval_request_event r ON r.audit_seq = a.sequence
    WHERE a.tenant=t AND a.project=p AND a.sequence>lo AND (hi IS NULL OR a.sequence<=hi)
    ORDER BY a.sequence LIMIT 257;
$$;


REVOKE ALL ON FUNCTION writ_ledger.enterprise_audit_bytes(writ_ledger.enterprise_audit_facts,boolean),
    writ_ledger.anchor_enterprise_fact(writ_ledger.enterprise_audit_facts,boolean),
    writ_ledger.capture_enterprise_fact(),writ_ledger.read_enterprise_fact(bigint) FROM PUBLIC;
COMMIT;
