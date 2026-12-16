-- Passkey-authenticated read sessions for the trusted scoped M4 process.
BEGIN;
CREATE TABLE writ_ledger.m4_read_login (
    id text PRIMARY KEY, tenant text NOT NULL, project text NOT NULL, epoch bigint NOT NULL,
    issuer text NOT NULL, subject text NOT NULL, page text NOT NULL, idem text NOT NULL,
    rp_id text NOT NULL, origin text NOT NULL, channel text NOT NULL, allowed text[] NOT NULL,
    state bytea NOT NULL, digest text NOT NULL UNIQUE, issued text NOT NULL, expires text NOT NULL,
    status text NOT NULL DEFAULT 'issued' CHECK(status IN ('issued','refused','consumed')),
    credential text REFERENCES writ_ledger.m4_passkey, accepted text, response_digest text,
    audit_seq bigint UNIQUE REFERENCES writ_ledger.audit_event,
    FOREIGN KEY(tenant,project,issuer,subject) REFERENCES writ_ledger.m4_human,
    CHECK ((status='consumed') = (credential IS NOT NULL AND accepted IS NOT NULL
        AND response_digest IS NOT NULL AND audit_seq IS NOT NULL))
);
-- All passkey purposes share one uniqueness boundary. Hold writes through
-- backfill and trigger installation, including upgrades with existing rows.
LOCK TABLE writ_ledger.m4_challenge,writ_ledger.m4_revocation IN SHARE ROW EXCLUSIVE MODE;
CREATE TABLE writ_ledger.m4_challenge_identity (
    id text PRIMARY KEY, state_digest bytea NOT NULL UNIQUE
);
INSERT INTO writ_ledger.m4_challenge_identity
    SELECT id,sha256(state) FROM writ_ledger.m4_challenge UNION ALL
    SELECT id,sha256(state) FROM writ_ledger.m4_revocation;
CREATE FUNCTION writ_ledger.m4_remember_challenge() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO writ_ledger.m4_challenge_identity VALUES(NEW.id,sha256(NEW.state));
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 challenge identity missing'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER m4_id AFTER INSERT ON writ_ledger.m4_challenge FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_remember_challenge();
CREATE TRIGGER m4_id AFTER INSERT ON writ_ledger.m4_revocation FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_remember_challenge();
CREATE TRIGGER m4_id AFTER INSERT ON writ_ledger.m4_read_login FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_remember_challenge();
REVOKE ALL ON writ_ledger.m4_challenge_identity,writ_ledger.m4_read_login FROM PUBLIC;
REVOKE ALL ON FUNCTION writ_ledger.m4_remember_challenge() FROM PUBLIC;
CREATE FUNCTION writ_ledger.m4_read_actor(t text,p text,s text,g text,e bigint,i text,h text)
RETURNS TABLE(rp_id text,origin text,channel text,now_s bigint,now_ns integer,
    enrolled_at text,enrolled_by_issuer text,enrolled_by_subject text,credential text,material bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    PERFORM FROM writ_ledger.m4_identity_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 identity fence absent'; END IF;
    RETURN QUERY SELECT f.rp_id,f.origin,f.channel,z.floor_s,z.floor_ns,
        a.enrolled_at,a.enrolled_by_issuer,a.enrolled_by_subject,k.credential,k.material
        FROM writ_ledger.m4_human a JOIN writ_ledger.m4_passkey k USING(tenant,project,issuer,subject)
        JOIN writ_ledger.m4_profile f USING(tenant,project) JOIN writ_ledger.time_floor z USING(tenant,project)
        WHERE (a.tenant,a.project,a.issuer,a.subject)=(t,p,i,h) AND NOT(a.withdrawn OR k.withdrawn)
        AND NOT writ_ledger.m4_identity_revoked('subject',h,i)
        AND NOT writ_ledger.m4_identity_revoked('credential',k.credential,'') ORDER BY k.credential;
END $$;
CREATE FUNCTION writ_ledger.m4_login_issue(t text,p text,s text,g text,e bigint,i text,h text,
    page text,idem text,allowed text[],state bytea,digest text,issued text,expires text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE ch text:=gen_random_uuid()::text;
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 login unavailable'; END IF;
    INSERT INTO writ_ledger.m4_read_login(id,tenant,project,epoch,issuer,subject,page,idem,rp_id,origin,
        channel,allowed,state,digest,issued,expires)
        SELECT ch,t,p,e,i,h,page,idem,f.rp_id,f.origin,f.channel,allowed,state,digest,issued,expires
        FROM writ_ledger.m4_profile f WHERE (f.tenant,f.project)=(t,p);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 read challenge missing'; END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval','read_challenge_issued',issued,ch);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 read issue audit missing'; END IF;
    RETURN ch;
END $$;
CREATE FUNCTION writ_ledger.m4_login_row(t text,p text,s text,g text,e bigint,ch text)
RETURNS SETOF writ_ledger.m4_read_login LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT c.* FROM writ_ledger.m4_read_login c JOIN writ_ledger.m4_profile f USING(tenant,project)
        WHERE (c.tenant,c.project,c.id,c.epoch)=(t,p,ch,e)
        AND EXISTS(SELECT FROM writ_ledger.m4_challenge_identity u WHERE (u.id,u.state_digest)=(c.id,sha256(c.state)))
        AND (c.rp_id,c.origin,c.channel)=(f.rp_id,f.origin,f.channel)
        AND (c.status<>'consumed' OR EXISTS(SELECT FROM writ_ledger.audit_event a WHERE
            (a.sequence,a.tenant,a.project,a.epoch,a.event_class,a.code,a.operator_id,a.effective)=
            (c.audit_seq,t,p,e,'approval','read_session',ch,c.accepted)));
END $$;
CREATE FUNCTION writ_ledger.m4_login_refuse(t text,p text,s text,g text,e bigint,ch text,why text,at_time text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 login unavailable'; END IF;
    UPDATE writ_ledger.m4_read_login SET status='refused' WHERE (tenant,project,id,epoch,status)=(t,p,ch,e,'issued');
    IF NOT FOUND AND EXISTS(SELECT FROM writ_ledger.m4_read_login WHERE (tenant,project,id,epoch,status)=(t,p,ch,e,'issued')) THEN
        RAISE EXCEPTION 'M4 read challenge refusal missing';
    END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'refusal',why,at_time,ch);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 refusal audit missing'; END IF;
END $$;
CREATE FUNCTION writ_ledger.m4_login_commit(t text,p text,s text,g text,e bigint,ch text,cred text,
    at_time text,response_hash text,material_update bytea)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c writ_ledger.m4_read_login; seq bigint;
BEGIN
    SELECT * INTO STRICT c FROM writ_ledger.m4_login_row(t,p,s,g,e,ch) WHERE status='issued';
    IF NOT EXISTS(SELECT FROM writ_ledger.m4_read_actor(t,p,s,g,e,c.issuer,c.subject) a
        WHERE a.credential=cred AND cred=ANY(c.allowed)
        AND writ_ledger.approval_instant(at_time) = a.now_s::numeric*1000000000+a.now_ns
        AND writ_ledger.approval_instant(c.issued) <= writ_ledger.approval_instant(at_time)
        AND writ_ledger.approval_instant(at_time) < writ_ledger.approval_instant(c.expires))
        THEN RAISE EXCEPTION 'M4 login credential or time unavailable'; END IF;
    IF material_update IS NOT NULL THEN
        UPDATE writ_ledger.m4_passkey SET material=material_update WHERE credential=cred;
        IF NOT FOUND THEN RAISE EXCEPTION 'M4 credential unavailable'; END IF;
    END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval','read_session',at_time,ch) RETURNING sequence INTO STRICT seq;
    UPDATE writ_ledger.m4_read_login SET status='consumed',accepted=at_time,credential=cred,
        response_digest=response_hash,audit_seq=seq WHERE id=ch AND status='issued';
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 login consumption missing'; END IF;
    RETURN seq;
END $$;
CREATE FUNCTION writ_ledger.m4_inbox_ids(t text,p text,s text,g text,e bigint,cursor_id text)
RETURNS TABLE(request_id text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT a.request_id FROM writ_ledger.approval_request a
        JOIN writ_ledger.approval_request_event v USING(request_id)
        JOIN writ_ledger.m4_profile f USING(tenant,project)
        WHERE (a.tenant,a.project,a.status)=(t,p,'pending') AND a.request_id>cursor_id
        AND a.context::jsonb #>> '{requester,issuer}'=f.ordinary_realm
        AND writ_ledger.is_ordinary_approval_context(a.context,a.context_fingerprint,
            a.request_id,t,p,a.created_at,a.expires_at,v.request_fingerprint,v.policy_bundle_sha)
        ORDER BY a.request_id LIMIT 51;
END $$;
CREATE FUNCTION writ_ledger.m4_credential_lengths(t text,p text,s text,g text,e bigint,rp text,expected_origin text,expected_channel text)
RETURNS TABLE(bytes integer) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) OR NOT EXISTS (
        SELECT FROM writ_ledger.m4_profile f
        WHERE (f.tenant,f.project,f.rp_id,f.origin,f.channel)=(t,p,rp,expected_origin,expected_channel)) THEN RAISE EXCEPTION 'M4 login unavailable'; END IF;
    RETURN QUERY SELECT DISTINCT length(k.credential)/2 FROM writ_ledger.m4_passkey k
        JOIN writ_ledger.m4_human h USING(tenant,project,issuer,subject)
        WHERE (k.tenant,k.project)=(t,p) AND NOT (h.withdrawn OR k.withdrawn)
        AND NOT writ_ledger.m4_identity_revoked('subject',h.subject,h.issuer)
        AND NOT writ_ledger.m4_identity_revoked('credential',k.credential,'') ORDER BY 1;
END $$;
REVOKE ALL ON FUNCTION writ_ledger.m4_credential_lengths(text,text,text,text,bigint,text,text,text), writ_ledger.m4_inbox_ids(text,text,text,text,bigint,text), writ_ledger.m4_read_actor(text,text,text,text,bigint,text,text),
    writ_ledger.m4_login_issue(text,text,text,text,bigint,text,text,text,text,text[],bytea,text,text,text),
    writ_ledger.m4_login_row(text,text,text,text,bigint,text),
    writ_ledger.m4_login_refuse(text,text,text,text,bigint,text,text,text),
    writ_ledger.m4_login_commit(text,text,text,text,bigint,text,text,text,text,bytea) FROM PUBLIC;
COMMIT;
