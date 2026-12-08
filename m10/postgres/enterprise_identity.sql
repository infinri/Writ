-- Deployment-owned profiles. Installation enrolls no authority or human.
BEGIN;
CREATE TABLE writ_ledger.enterprise_identity_profile (
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    issuer text COLLATE "C" NOT NULL CHECK (issuer <> ''),
    audience text COLLATE "C" NOT NULL CHECK (audience <> ''),
    verifier regrole NOT NULL, registrar regrole NOT NULL CHECK (registrar <> verifier),
    acr text COLLATE "C" NOT NULL CHECK (acr <> ''),
    amr text[] NOT NULL CHECK (cardinality(amr)>0 AND array_position(amr,NULL) IS NULL AND NOT (''=ANY(amr))),
    max_age_seconds integer NOT NULL CHECK (max_age_seconds>0),
    PRIMARY KEY (tenant,project),
    FOREIGN KEY (tenant,project,verifier) REFERENCES writ_ledger.scope_role,
    FOREIGN KEY (tenant,project,registrar) REFERENCES writ_ledger.scope_role
);
CREATE TABLE writ_ledger.enterprise_enrollment (
    enrollment uuid PRIMARY KEY, tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    issuer text COLLATE "C" NOT NULL, subject_id text COLLATE "C" NOT NULL CHECK(subject_id<>''),
    credential text COLLATE "C" NOT NULL CHECK(credential<>''), permission text NOT NULL CHECK(permission='approver'),
    enrolled_by name NOT NULL, enrolled_epoch bigint NOT NULL, revoked_by name, revoked_epoch bigint,
    CHECK ((revoked_by IS NULL)=(revoked_epoch IS NULL)),
    FOREIGN KEY (tenant,project) REFERENCES writ_ledger.enterprise_identity_profile
);
CREATE UNIQUE INDEX enterprise_current_enrollment ON writ_ledger.enterprise_enrollment
    (tenant,project,issuer,subject_id,credential,permission) WHERE revoked_epoch IS NULL;
CREATE TABLE writ_ledger.enterprise_challenge (
    operation uuid PRIMARY KEY, nonce uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    enrollment uuid NOT NULL REFERENCES writ_ledger.enterprise_enrollment,
    request_id text COLLATE "C" NOT NULL REFERENCES writ_ledger.approval_request,
    request_digest text NOT NULL, issued_epoch bigint NOT NULL, issued_ns numeric NOT NULL,
    issuer text COLLATE "C" NOT NULL, audience text COLLATE "C" NOT NULL, verifier regrole NOT NULL,
    acr text COLLATE "C" NOT NULL, amr text[] NOT NULL, max_age_seconds integer NOT NULL,
    token_digest text, auth_time bigint, token_expires bigint, verified_amr text[], verified_by name, verified_ns numeric,
    UNIQUE (verifier,token_digest)
);

CREATE FUNCTION writ_ledger.enterprise_enroll(t text,p text,s text,g text,e bigint,id uuid,
    provider text,human text,cred text,withdraw boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE profile writ_ledger.enterprise_identity_profile; prior writ_ledger.enterprise_enrollment;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' THEN RETURN false; END IF;
    IF writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e OR e IS NULL THEN RETURN false; END IF;
    SELECT i.* INTO profile FROM writ_ledger.enterprise_identity_profile i WHERE i.tenant=t AND i.project=p FOR SHARE;
    IF NOT FOUND OR profile.registrar::oid<>session_user::regrole::oid OR provider IS DISTINCT FROM profile.issuer
        OR id IS NULL OR nullif(human,'') IS NULL OR nullif(cred,'') IS NULL OR withdraw IS NULL THEN RETURN false; END IF;
    SELECT a.* INTO prior FROM writ_ledger.enterprise_enrollment a WHERE a.enrollment=id;
    IF FOUND THEN
        IF (prior.tenant,prior.project,prior.issuer,prior.subject_id,prior.credential) IS DISTINCT FROM
            (t,p,provider,human,cred) THEN RETURN false; END IF;
        IF withdraw AND prior.revoked_epoch IS NULL THEN
            UPDATE writ_ledger.enterprise_enrollment SET revoked_by=session_user,revoked_epoch=e WHERE enrollment=id;
            RETURN FOUND;
        END IF;
        RETURN withdraw=(prior.revoked_epoch IS NOT NULL);
    END IF;
    IF withdraw THEN RETURN false; END IF;
    INSERT INTO writ_ledger.enterprise_enrollment
        (enrollment,tenant,project,issuer,subject_id,credential,permission,enrolled_by,enrolled_epoch)
        VALUES(id,t,p,provider,human,cred,'approver',session_user,e) ON CONFLICT DO NOTHING;
    RETURN FOUND;
END;
$$;

CREATE FUNCTION writ_ledger.begin_enterprise_challenge(t text,p text,s text,g text,e bigint,
    op uuid,enrolled uuid,req text,display_digest text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE profile writ_ledger.enterprise_identity_profile; head numeric; result uuid;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' THEN RETURN NULL; END IF;
    IF writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e OR e IS NULL THEN RETURN NULL; END IF;
    SELECT i.* INTO profile FROM writ_ledger.enterprise_identity_profile i WHERE i.tenant=t AND i.project=p FOR SHARE;
    IF NOT FOUND OR profile.verifier::oid<>session_user::regrole::oid THEN RETURN NULL; END IF;
    SELECT greatest(f.floor_s::numeric*1000000000+f.floor_ns,extract(epoch FROM statement_timestamp())*1000000000) INTO head FROM writ_ledger.time_floor f WHERE f.tenant=t AND f.project=p;
    IF NOT EXISTS (SELECT FROM writ_ledger.enterprise_enrollment a WHERE a.enrollment=enrolled AND a.tenant=t
        AND a.project=p AND a.issuer=profile.issuer AND a.revoked_epoch IS NULL) OR NOT EXISTS (
        SELECT FROM writ_ledger.approval_request r JOIN writ_ledger.approval_request_event ev USING (request_id)
        WHERE r.request_id=req AND r.tenant=t AND r.project=p AND r.context_fingerprint=display_digest AND r.status='pending'
        AND writ_ledger.is_ordinary_approval_context(r.context,display_digest,req,t,p,r.created_at,r.expires_at,ev.request_fingerprint,ev.policy_bundle_sha)
        AND head>=writ_ledger.approval_instant(r.created_at) AND head<writ_ledger.approval_instant(r.expires_at)
    ) THEN RETURN NULL; END IF;
    INSERT INTO writ_ledger.enterprise_challenge(operation,enrollment,request_id,request_digest,issued_epoch,issued_ns,
        issuer,audience,verifier,acr,amr,max_age_seconds)
        VALUES(op,enrolled,req,display_digest,e,head,profile.issuer,profile.audience,profile.verifier,profile.acr,profile.amr,
        profile.max_age_seconds) ON CONFLICT(operation) DO NOTHING;
    SELECT c.nonce INTO result FROM writ_ledger.enterprise_challenge c WHERE c.operation=op AND c.token_digest IS NULL
        AND (c.enrollment,c.request_id,c.request_digest,c.issued_epoch,c.issuer,c.audience,c.verifier,c.acr,c.amr,c.max_age_seconds)
          =(enrolled,req,display_digest,e,profile.issuer,profile.audience,profile.verifier,profile.acr,profile.amr,profile.max_age_seconds)
        AND head>=c.issued_ns AND head<c.issued_ns+c.max_age_seconds::numeric*1000000000;
    RETURN result;
END;
$$;

-- The configured verifier must already have validated the code exchange and signed ID token,
-- including issuer keys, exact audience/authorized party, nonce and provider-defined credential identity.
-- This routine accepts its evidence only. It cannot issue a human decision or an execution grant.
CREATE FUNCTION writ_ledger.verify_enterprise_challenge(t text,p text,s text,g text,e bigint,op uuid,n uuid,
    iss text,aud text,human text,cred text,observed_acr text,observed_amr text[],authenticated bigint,expires bigint,token text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE profile writ_ledger.enterprise_identity_profile; c writ_ledger.enterprise_challenge; head numeric;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' THEN RETURN false; END IF;
    IF writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e OR e IS NULL THEN RETURN false; END IF;
    SELECT i.* INTO profile FROM writ_ledger.enterprise_identity_profile i WHERE i.tenant=t AND i.project=p FOR SHARE;
    IF NOT FOUND OR profile.verifier::oid<>session_user::regrole::oid THEN RETURN false; END IF;
    SELECT q.* INTO c FROM writ_ledger.enterprise_challenge q WHERE q.operation=op AND q.nonce=n AND q.issued_epoch=e;
    IF NOT FOUND OR (iss,aud,observed_acr,c.verifier,c.amr,c.max_age_seconds) IS DISTINCT FROM
        (profile.issuer,profile.audience,profile.acr,profile.verifier,profile.amr,profile.max_age_seconds)
        OR (iss,aud,observed_acr) IS DISTINCT FROM (c.issuer,c.audience,c.acr)
        OR (observed_amr @> profile.amr) IS DISTINCT FROM true
        OR token IS NULL OR token !~ '^sha256:[0-9a-f]{64}$' OR authenticated IS NULL OR expires IS NULL THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT FROM writ_ledger.enterprise_enrollment a WHERE a.enrollment=c.enrollment AND a.tenant=t
        AND a.project=p AND a.issuer=iss AND a.subject_id=human AND a.credential=cred AND a.revoked_epoch IS NULL) THEN RETURN false; END IF;
    SELECT greatest(f.floor_s::numeric*1000000000+f.floor_ns,extract(epoch FROM statement_timestamp())*1000000000) INTO head FROM writ_ledger.time_floor f WHERE f.tenant=t AND f.project=p;
    IF head IS NULL OR head<c.issued_ns OR head>=c.issued_ns+c.max_age_seconds::numeric*1000000000
        OR head>=expires::numeric*1000000000 OR authenticated<floor(c.issued_ns/1000000000)
        OR authenticated::numeric*1000000000>head
        OR head>=(authenticated::numeric+c.max_age_seconds)*1000000000 OR NOT EXISTS (
        SELECT FROM writ_ledger.approval_request r WHERE r.request_id=c.request_id
        AND r.tenant=t AND r.project=p AND r.status='pending' AND r.context_fingerprint=c.request_digest
        AND head<writ_ledger.approval_instant(r.expires_at)) THEN RETURN false; END IF;
    IF c.token_digest IS NOT NULL THEN
        RETURN (token,authenticated,expires,observed_amr)=(c.token_digest,c.auth_time,c.token_expires,c.verified_amr);
    END IF;
    UPDATE writ_ledger.enterprise_challenge SET token_digest=token,auth_time=authenticated,token_expires=expires,
        verified_amr=observed_amr,verified_by=session_user,verified_ns=head WHERE operation=op;
    RETURN FOUND;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.enterprise_enroll(text,text,text,text,bigint,uuid,text,text,text,boolean),
 writ_ledger.begin_enterprise_challenge(text,text,text,text,bigint,uuid,uuid,text,text),
 writ_ledger.verify_enterprise_challenge(text,text,text,text,bigint,uuid,uuid,text,text,text,text,text,text[],bigint,bigint,text)
 FROM PUBLIC;
COMMIT;
