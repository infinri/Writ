-- Private storage for the existing trusted M4 channel. Installing these tables
-- designates no login, issuer, human, credential, or ordinary ingress realm.
BEGIN;
CREATE TABLE writ_ledger.m4_profile (
    tenant text NOT NULL, project text NOT NULL, authority regrole NOT NULL,
    rp_id text NOT NULL, origin text NOT NULL, channel text NOT NULL,
    ordinary_realm text NOT NULL,
    PRIMARY KEY(tenant,project),
    FOREIGN KEY(tenant,project,authority) REFERENCES writ_ledger.scope_role
);
CREATE TABLE writ_ledger.m4_human (
    tenant text NOT NULL, project text NOT NULL, issuer text NOT NULL, subject text NOT NULL,
    enrolled_at text NOT NULL, enrolled_by_issuer text NOT NULL, enrolled_by_subject text NOT NULL,
    linked_issuers text[] NOT NULL, linked_subjects text[] NOT NULL,
    withdrawn boolean NOT NULL DEFAULT false,
    CHECK(cardinality(linked_issuers)=cardinality(linked_subjects)),
    PRIMARY KEY(tenant,project,issuer,subject),
    FOREIGN KEY(tenant,project) REFERENCES writ_ledger.m4_profile
);
CREATE TABLE writ_ledger.m4_approver_role (
    tenant text NOT NULL, project text NOT NULL, issuer text NOT NULL, subject text NOT NULL,
    assignment text PRIMARY KEY, granted_at text NOT NULL, withdrawn boolean NOT NULL DEFAULT false,
    permission text NOT NULL DEFAULT 'approver' CHECK(permission IN ('approver','revoker')),
    global_scope boolean NOT NULL DEFAULT false CHECK(NOT global_scope OR permission='revoker'),
    FOREIGN KEY(tenant,project,issuer,subject) REFERENCES writ_ledger.m4_human
);
CREATE UNIQUE INDEX m4_current_role ON writ_ledger.m4_approver_role
    (tenant,project,issuer,subject,permission,global_scope) WHERE NOT withdrawn;
CREATE TABLE writ_ledger.m4_passkey (
    tenant text NOT NULL, project text NOT NULL, issuer text NOT NULL, subject text NOT NULL,
    credential text PRIMARY KEY, material bytea NOT NULL, withdrawn boolean NOT NULL DEFAULT false,
    FOREIGN KEY(tenant,project,issuer,subject) REFERENCES writ_ledger.m4_human
);
CREATE TABLE writ_ledger.m4_challenge (
    id text PRIMARY KEY, request_id text NOT NULL REFERENCES writ_ledger.approval_request,
    tenant text NOT NULL, project text NOT NULL, issuer text NOT NULL, subject text NOT NULL,
    assignment text NOT NULL REFERENCES writ_ledger.m4_approver_role, issued_epoch bigint NOT NULL,
    rp_id text NOT NULL, origin text NOT NULL, channel text NOT NULL,
    operation text NOT NULL CHECK(operation IN ('approve','deny')), context_digest text NOT NULL,
    key text NOT NULL, allowed text[] NOT NULL, state bytea NOT NULL, state_digest text NOT NULL UNIQUE,
    issued_at text NOT NULL, expires_at text NOT NULL, status text NOT NULL DEFAULT 'issued'
        CHECK(status IN ('issued','refused','consumed')),
    refusal text, credential text REFERENCES writ_ledger.m4_passkey,
    decided_at text, binding text, grant_expires text, withdrawn boolean NOT NULL DEFAULT false,
    audit_seq bigint UNIQUE REFERENCES writ_ledger.audit_event,
    FOREIGN KEY(tenant,project,issuer,subject) REFERENCES writ_ledger.m4_human
);
CREATE UNIQUE INDEX m4_request_decision ON writ_ledger.m4_challenge(request_id) WHERE status='consumed';

-- Withdrawal, enrollment and deployment configuration mutations must take the
-- same scope fence as reserve, dispatch and ceremony transactions. These
-- authority tables have no runtime DML grants.
CREATE FUNCTION writ_ledger.m4_lock_authority_change() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE t text; p text;
BEGIN
    IF TG_OP='DELETE' THEN t:=OLD.tenant; p:=OLD.project;
    ELSE t:=NEW.tenant; p:=NEW.project; END IF;
    IF TG_OP='UPDATE' AND (t,p) IS DISTINCT FROM (OLD.tenant,OLD.project) THEN
        RAISE EXCEPTION 'M4 authority cannot change scope';
    END IF;
    PERFORM FROM writ_migration.writer_admission a WHERE a.tenant=t AND a.project=p FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 scope absent'; END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER m4_profile_fence BEFORE INSERT OR UPDATE OR DELETE ON writ_ledger.m4_profile
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_lock_authority_change();
CREATE TRIGGER m4_human_fence BEFORE INSERT OR UPDATE OR DELETE ON writ_ledger.m4_human
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_lock_authority_change();
CREATE TRIGGER m4_role_fence BEFORE INSERT OR UPDATE OR DELETE ON writ_ledger.m4_approver_role
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_lock_authority_change();
CREATE TRIGGER m4_passkey_fence BEFORE INSERT OR UPDATE OR DELETE ON writ_ledger.m4_passkey
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_lock_authority_change();
CREATE TRIGGER m4_challenge_fence BEFORE INSERT OR UPDATE OR DELETE ON writ_ledger.m4_challenge
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_lock_authority_change();

-- Global M4 identity withdrawal is ordered with every scope using that
-- identity. Admission of scoped authorities alone cannot designate a global revoker.
CREATE TABLE writ_ledger.m4_identity_fence (
    singleton boolean PRIMARY KEY CHECK(singleton)
);
INSERT INTO writ_ledger.m4_identity_fence VALUES(true);
CREATE TABLE writ_ledger.m4_identity_withdrawal (
    kind text NOT NULL CHECK(kind IN ('subject','credential','role')),
    target text NOT NULL, target_issuer text NOT NULL, challenge text NOT NULL UNIQUE,
    PRIMARY KEY(kind,target,target_issuer)
);
CREATE FUNCTION writ_ledger.m4_identity_revoked(k text,id text,i text)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS(SELECT FROM writ_ledger.m4_identity_withdrawal w
                  WHERE (w.kind,w.target,w.target_issuer)=(k,id,i))
$$;
CREATE FUNCTION writ_ledger.m4_guard(t text,p text,s text,g text,e bigint) RETURNS boolean
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF e IS NULL OR current_setting('transaction_isolation') <> 'read committed'
        OR writ_ledger.current_epoch(t,p,s,g,true) IS DISTINCT FROM e THEN RETURN false; END IF;
    RETURN EXISTS(SELECT FROM writ_ledger.m4_profile f
        JOIN pg_roles principal ON principal.oid=f.authority::oid
        WHERE (f.tenant,f.project,principal.rolname)=(t,p,session_user));
END $$;
CREATE FUNCTION writ_ledger.m4_context(t text,p text,s text,g text,e bigint,req text)
RETURNS TABLE(context text,status text,rp_id text,origin text,channel text,now_s bigint,now_ns integer,new_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT a.context,a.status,f.rp_id,f.origin,f.channel,h.floor_s,h.floor_ns,gen_random_uuid()::text
        FROM writ_ledger.approval_request a JOIN writ_ledger.approval_request_event v USING(request_id)
        JOIN writ_ledger.time_floor h USING(tenant,project) JOIN writ_ledger.m4_profile f USING(tenant,project)
        WHERE (a.tenant,a.project,a.request_id)=(t,p,req)
        AND a.context::jsonb #>> '{requester,issuer}'=f.ordinary_realm
        AND writ_ledger.is_ordinary_approval_context(a.context,a.context_fingerprint,
            req,t,p,a.created_at,a.expires_at,v.request_fingerprint,v.policy_bundle_sha);
END $$;
CREATE FUNCTION writ_ledger.m4_issue(t text,p text,s text,g text,e bigint,id text,req text,
    i text,h text,role_id text,op text,digest text,k text,allowed text[],state bytea,sd text,issued text,expires text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    INSERT INTO writ_ledger.m4_challenge(id,request_id,tenant,project,issuer,subject,assignment,issued_epoch,
        rp_id,origin,channel,operation,context_digest,key,allowed,state,state_digest,issued_at,expires_at)
        SELECT id,req,t,p,i,h,role_id,e,f.rp_id,f.origin,f.channel,op,digest,k,allowed,state,sd,issued,expires
        FROM writ_ledger.m4_profile f JOIN writ_ledger.approval_request a USING(tenant,project)
        WHERE (a.tenant,a.project,a.request_id,a.context_fingerprint,a.status)=(t,p,req,digest,'pending');
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 refusal issuing challenge'; END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval','challenge_issued',issued,id);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 challenge event missing'; END IF;
END $$;
CREATE FUNCTION writ_ledger.m4_read_challenge(t text,p text,s text,g text,e bigint,ch text)
RETURNS SETOF writ_ledger.m4_challenge LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT c.* FROM writ_ledger.m4_challenge c WHERE (c.tenant,c.project,c.id)=(t,p,ch);
END $$;
CREATE FUNCTION writ_ledger.m4_refuse(t text,p text,s text,g text,e bigint,ch text,reason text,at_time text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    IF EXISTS(SELECT FROM writ_ledger.m4_challenge WHERE (tenant,project,id,status)=(t,p,ch,'issued')) THEN
        UPDATE writ_ledger.m4_challenge SET status='refused',refusal=reason WHERE (tenant,project,id,status)=(t,p,ch,'issued');
        IF NOT FOUND THEN RAISE EXCEPTION 'M4 terminal refusal missing'; END IF;
    END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'refusal',reason,at_time,ch);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 refusal event missing'; END IF;
END $$;
-- Only the admitted M4 process may call this routine, after the M4 verifier,
-- challenge.check and decide succeed in its open fenced transaction. Keep all
-- ordinary broker/effect/runtime logins outside this privilege.
CREATE FUNCTION writ_ledger.m4_commit(t text,p text,s text,g text,e bigint,ch text,cred text,
    at_time text,grant_binding text,grant_expires text,material_update bytea)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c writ_ledger.m4_challenge; decision text; seq bigint;
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    SELECT q.* INTO STRICT c FROM writ_ledger.m4_challenge q
        WHERE (q.tenant,q.project,q.id,q.issued_epoch,q.status)=(t,p,ch,e,'issued');
    decision:=CASE WHEN c.operation='approve' THEN 'approved' ELSE 'denied' END;
    IF (decision='approved') IS DISTINCT FROM (grant_binding IS NOT NULL AND grant_expires IS NOT NULL)
        OR (cred=ANY(c.allowed)) IS DISTINCT FROM true THEN RAISE EXCEPTION 'invalid M4 decision'; END IF;
    UPDATE writ_ledger.approval_request SET status=decision
        WHERE (tenant,project,request_id,status,context_fingerprint)=(t,p,c.request_id,'pending',c.context_digest);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 request unavailable'; END IF;
    IF material_update IS NOT NULL THEN
        UPDATE writ_ledger.m4_passkey SET material=material_update
            WHERE (tenant,project,issuer,subject,credential,withdrawn)=(t,p,c.issuer,c.subject,cred,false);
        IF NOT FOUND THEN RAISE EXCEPTION 'M4 credential unavailable'; END IF;
    END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval',decision,at_time,ch) RETURNING sequence INTO STRICT seq;
    UPDATE writ_ledger.m4_challenge SET status='consumed',credential=cred,decided_at=at_time,
        binding=grant_binding,grant_expires=m4_commit.grant_expires,audit_seq=seq WHERE id=ch;
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 consumed decision missing'; END IF;
END $$;
-- Internal only. Call under the authoritative scope fence. Historical and
-- imported approval labels have no consumed decision or grant construction.
CREATE FUNCTION writ_ledger.current_m4_grant(t text,p text,grant_label text)
RETURNS TABLE(binding text,expires_at text,issuer text,subject text,channel text,approved_at text,
    challenge_id text,request_fingerprint text,policy_bundle_sha text,agent_issuer text,agent_subject text,
    requester_issuer text,revoked boolean,approval_context jsonb)
LANGUAGE sql SET search_path=pg_catalog AS $$
    SELECT c.binding,c.grant_expires,c.issuer,c.subject,c.channel,c.decided_at,c.id,v.request_fingerprint,v.policy_bundle_sha,
        a.context::jsonb #>> '{agent,issuer}',a.context::jsonb #>> '{agent,subject}',a.context::jsonb #>> '{requester,issuer}',
        (c.withdrawn OR h.withdrawn OR k.withdrawn OR r.withdrawn
         OR writ_ledger.m4_identity_revoked('subject',c.subject,c.issuer)
         OR writ_ledger.m4_identity_revoked('credential',c.credential,'')
         OR writ_ledger.m4_identity_revoked('role',c.assignment,'')
         OR (f.rp_id,f.origin,f.channel,f.ordinary_realm) IS DISTINCT FROM
            (c.rp_id,c.origin,c.channel,a.context::jsonb #>> '{requester,issuer}')),a.context::jsonb
        FROM writ_ledger.m4_challenge c JOIN writ_ledger.approval_request a USING(tenant,project,request_id)
        JOIN writ_ledger.approval_request_event v USING(request_id)
        JOIN writ_ledger.m4_profile f USING(tenant,project)
        JOIN writ_ledger.m4_human h USING(tenant,project,issuer,subject)
        JOIN writ_ledger.m4_passkey k USING(tenant,project,issuer,subject,credential)
        JOIN writ_ledger.m4_approver_role r USING(tenant,project,issuer,subject,assignment)
        JOIN writ_ledger.audit_event ev ON (ev.sequence,ev.tenant,ev.project,ev.code,ev.operator_id)=(c.audit_seq,t,p,'approved',c.id)
        WHERE (c.tenant,c.project,c.status,c.operation,a.status,c.context_digest)=(t,p,'consumed','approve','approved',a.context_fingerprint)
        AND writ_ledger.is_ordinary_approval_context(a.context,c.context_digest,a.request_id,t,p,
            a.created_at,a.expires_at,v.request_fingerprint,v.policy_bundle_sha)
        AND c.binding IS NOT NULL AND grant_label='approval/'||a.request_id
$$;
REVOKE ALL ON FUNCTION writ_ledger.m4_lock_authority_change(),
 writ_ledger.m4_guard(text,text,text,text,bigint),
 writ_ledger.m4_context(text,text,text,text,bigint,text),
 writ_ledger.m4_identity_revoked(text,text,text),
 writ_ledger.m4_issue(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text[],bytea,text,text,text),
 writ_ledger.m4_read_challenge(text,text,text,text,bigint,text),
 writ_ledger.m4_refuse(text,text,text,text,bigint,text,text,text),
 writ_ledger.m4_commit(text,text,text,text,bigint,text,text,text,text,text,bytea),
 writ_ledger.current_m4_grant(text,text,text) FROM PUBLIC;
COMMIT;
