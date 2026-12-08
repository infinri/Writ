-- Explicit human intent and the registrar's complete requester/agent identity links for an enrollment.
BEGIN;
CREATE TABLE writ_ledger.enterprise_enrollment_links (
    enrollment uuid PRIMARY KEY REFERENCES writ_ledger.enterprise_enrollment, linked jsonb NOT NULL,
    recorded_by name NOT NULL, epoch bigint NOT NULL
);
CREATE TABLE writ_ledger.enterprise_review (
    operation uuid PRIMARY KEY REFERENCES writ_ledger.enterprise_challenge,
    verdict text NOT NULL CHECK(verdict IN ('approved','denied'))
);
CREATE FUNCTION writ_ledger.enterprise_link_enrollment(t text,p text,s text,g text,e bigint,id uuid,links jsonb)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF e IS NULL OR current_setting('transaction_isolation')<>'read committed'
        OR writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e
        OR jsonb_typeof(links) IS DISTINCT FROM 'array' THEN RETURN false; END IF;
    IF NOT EXISTS(SELECT FROM writ_ledger.enterprise_identity_profile profile
        JOIN writ_ledger.enterprise_enrollment a USING(tenant,project,issuer)
        WHERE profile.registrar=session_user::regrole AND a.enrollment=id AND a.tenant=t AND a.project=p AND a.revoked_epoch IS NULL)
        THEN RETURN false; END IF;
    IF EXISTS(SELECT FROM jsonb_array_elements(links) AS item(value) WHERE jsonb_typeof(value)<>'object'
        OR jsonb_typeof(value->'issuer') IS DISTINCT FROM 'string' OR jsonb_typeof(value->'subject') IS DISTINCT FROM 'string'
        OR value->>'issuer'='' OR value->>'subject'='' OR value - ARRAY['issuer','subject']<>'{}'::jsonb)
        OR EXISTS(SELECT FROM jsonb_array_elements(links) AS item(value) GROUP BY value HAVING count(*)>1)
        THEN RETURN false; END IF;
    -- Immutable. Offboard this enrollment and explicitly enroll a new one to change its verified alias set.
    SELECT coalesce(jsonb_agg(value ORDER BY value::text COLLATE "C"),'[]') INTO links FROM jsonb_array_elements(links);
    INSERT INTO writ_ledger.enterprise_enrollment_links VALUES(id,links,session_user,e) ON CONFLICT DO NOTHING;
    RETURN FOUND OR EXISTS(SELECT FROM writ_ledger.enterprise_enrollment_links a WHERE a.enrollment=id AND a.linked=links);
END;
$$;

CREATE FUNCTION writ_ledger.enterprise_reviewer_separated(id uuid,req text) RETURNS boolean LANGUAGE sql
STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS(
        SELECT FROM writ_ledger.enterprise_enrollment a JOIN writ_ledger.enterprise_enrollment_links l USING(enrollment)
        JOIN writ_ledger.approval_request r ON (r.tenant,r.project)=(a.tenant,a.project)
        WHERE a.enrollment=id AND a.revoked_epoch IS NULL AND r.request_id=req AND r.status='pending'
        AND jsonb_typeof(r.context::jsonb->'requester')='object' AND r.context::jsonb ? 'agent'
        AND jsonb_typeof(r.context::jsonb->'agent') IN ('object','null')
        AND NOT EXISTS (
            SELECT FROM (VALUES(r.context::jsonb->'requester'),(nullif(r.context::jsonb->'agent','null'::jsonb))) parties(identity)
            WHERE identity IS NOT NULL AND (jsonb_typeof(identity->'issuer') IS DISTINCT FROM 'string'
                OR jsonb_typeof(identity->'subject') IS DISTINCT FROM 'string' OR identity->>'issuer'='' OR identity->>'subject'=''
                OR identity - ARRAY['issuer','subject']<>'{}'::jsonb
                OR identity=jsonb_build_object('issuer',a.issuer,'subject',a.subject_id) OR l.linked @> jsonb_build_array(identity))
        )
    )
$$;

CREATE FUNCTION writ_ledger.begin_enterprise_review(t text,p text,s text,g text,e bigint,op uuid,id uuid,req text,fp text,intent text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE nonce uuid;
BEGIN
    IF e IS NULL OR writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e OR intent IS NULL
        OR intent NOT IN ('approved','denied') OR NOT writ_ledger.enterprise_reviewer_separated(id,req) THEN RETURN NULL; END IF;
    -- A challenge issued without its verdict can never acquire one, including after an earlier release upgrade.
    IF EXISTS(SELECT FROM writ_ledger.enterprise_challenge c LEFT JOIN writ_ledger.enterprise_review r USING(operation)
        WHERE c.operation=op AND r.verdict IS DISTINCT FROM intent) THEN RETURN NULL; END IF;
    nonce:=writ_ledger.begin_enterprise_challenge(t,p,s,g,e,op,id,req,fp);
    IF nonce IS NULL THEN RETURN NULL; END IF;
    INSERT INTO writ_ledger.enterprise_review VALUES(op,intent) ON CONFLICT DO NOTHING;
    RETURN nonce;
END;
$$;
-- After the configured verifier's authenticated callback the broker may read the exact input to the decision.
-- This result cannot construct an ApprovedAssertion, produce a decision, or issue an executable grant.
CREATE FUNCTION writ_ledger.read_enterprise_review(t text,p text,s text,g text,e bigint,op uuid,token text)
RETURNS TABLE(verdict text,request_id text,display_digest text,issuer text,subject_id text,credential text,nonce uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE head numeric;
BEGIN
    IF e IS NULL OR current_setting('transaction_isolation')<>'read committed'
        OR writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e THEN RETURN; END IF;
    SELECT greatest(f.floor_s::numeric*1000000000+f.floor_ns,extract(epoch FROM statement_timestamp())*1000000000)
        INTO head FROM writ_ledger.time_floor f WHERE f.tenant=t AND f.project=p;
    RETURN QUERY SELECT r.verdict,c.request_id,c.request_digest,c.issuer,a.subject_id,a.credential,c.nonce
        FROM writ_ledger.enterprise_review r JOIN writ_ledger.enterprise_challenge c USING(operation)
        JOIN writ_ledger.enterprise_enrollment a USING(enrollment) JOIN writ_ledger.enterprise_identity_profile profile
            ON (profile.tenant,profile.project,profile.issuer)=(a.tenant,a.project,a.issuer)
        JOIN writ_ledger.approval_request target ON target.request_id=c.request_id
        WHERE (r.operation,a.tenant,a.project,c.token_digest,c.issued_epoch)=(op,t,p,token,e)
        AND (c.issuer,c.audience,c.acr,c.amr,c.verifier,c.max_age_seconds)=(profile.issuer,profile.audience,profile.acr,
            profile.amr,profile.verifier,profile.max_age_seconds)
        AND c.verifier=session_user::regrole AND c.verified_ns<=head AND head<c.token_expires::numeric*1000000000
        AND head<c.issued_ns+least(c.max_age_seconds,120)::numeric*1000000000
        AND head<(c.auth_time::numeric+c.max_age_seconds)*1000000000
        AND c.request_digest=target.context_fingerprint AND head<writ_ledger.approval_instant(target.expires_at)
        AND writ_ledger.enterprise_reviewer_separated(a.enrollment,c.request_id);
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.enterprise_link_enrollment(text,text,text,text,bigint,uuid,jsonb),
 writ_ledger.enterprise_reviewer_separated(uuid,text),
 writ_ledger.begin_enterprise_review(text,text,text,text,bigint,uuid,uuid,text,text,text),
 writ_ledger.read_enterprise_review(text,text,text,text,bigint,uuid,text) FROM PUBLIC;
COMMIT;
