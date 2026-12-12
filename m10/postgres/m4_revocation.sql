-- Same M4 channel, login, scope fence and trusted clock as approval. Install
-- after m4_grant_use. No login or human role is admitted by this migration.
BEGIN;
CREATE FUNCTION writ_ledger.m4_permission_actor(t text,p text,s text,g text,e bigint,i text,h text,perm text)
RETURNS TABLE(enrolled_at text,enrolled_by_issuer text,enrolled_by_subject text,
    linked_issuers text[],linked_subjects text[],assignment text,granted_at text,credential text,material bytea)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    PERFORM FROM writ_ledger.m4_identity_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 global identity fence unavailable'; END IF;
    RETURN QUERY SELECT a.enrolled_at,a.enrolled_by_issuer,a.enrolled_by_subject,a.linked_issuers,a.linked_subjects,
        r.assignment,r.granted_at,c.credential,c.material
        FROM writ_ledger.m4_human a JOIN writ_ledger.m4_approver_role r USING(tenant,project,issuer,subject)
        JOIN writ_ledger.m4_passkey c USING(tenant,project,issuer,subject)
        WHERE (a.tenant,a.project,a.issuer,a.subject)=(t,p,i,h)
        AND r.permission=CASE WHEN perm='global_revoker' THEN 'revoker' ELSE perm END
        AND r.global_scope=(perm='global_revoker') AND NOT(a.withdrawn OR r.withdrawn OR c.withdrawn)
        AND NOT writ_ledger.m4_identity_revoked('subject',a.subject,a.issuer)
        AND NOT writ_ledger.m4_identity_revoked('role',r.assignment,'')
        AND NOT writ_ledger.m4_identity_revoked('credential',c.credential,'') ORDER BY c.credential;
END $$;
CREATE FUNCTION writ_ledger.m4_actor(t text,p text,s text,g text,e bigint,i text,h text)
RETURNS TABLE(enrolled_at text,enrolled_by_issuer text,enrolled_by_subject text,
    linked_issuers text[],linked_subjects text[],assignment text,granted_at text,credential text,material bytea)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT * FROM writ_ledger.m4_permission_actor(t,p,s,g,e,i,h,'approver')
$$;

CREATE TABLE writ_ledger.m4_revocation (
    id text PRIMARY KEY, tenant text NOT NULL, project text NOT NULL, issued_epoch bigint NOT NULL,
    issuer text NOT NULL, subject text NOT NULL, assignment text NOT NULL REFERENCES writ_ledger.m4_approver_role,
    kind text NOT NULL CHECK(kind IN ('role','subject','credential','grant')), target text NOT NULL, target_issuer text NOT NULL,
    reason text NOT NULL, context_digest text NOT NULL, rp_id text NOT NULL, origin text NOT NULL, channel text NOT NULL,
    key text NOT NULL, allowed text[] NOT NULL, state bytea NOT NULL, state_digest text NOT NULL UNIQUE,
    issued_at text NOT NULL, expires_at text NOT NULL,
    status text NOT NULL DEFAULT 'issued' CHECK(status IN ('issued','consumed','refused')),
    refusal text, credential text REFERENCES writ_ledger.m4_passkey, response_digest text, decided_at text,
    use_state text CHECK(use_state IN ('unused','reserved','after_dispatch')), audit_seq bigint UNIQUE REFERENCES writ_ledger.audit_event,
    FOREIGN KEY(tenant,project,issuer,subject) REFERENCES writ_ledger.m4_human,
    CHECK ((status='consumed') = (audit_seq IS NOT NULL AND credential IS NOT NULL AND response_digest IS NOT NULL
        AND decided_at IS NOT NULL AND use_state IS NOT NULL))
);
ALTER TABLE writ_ledger.m4_identity_withdrawal ADD FOREIGN KEY(challenge) REFERENCES writ_ledger.m4_revocation(id);
CREATE UNIQUE INDEX m4_one_withdrawal ON writ_ledger.m4_revocation(tenant,project,kind,target,target_issuer)
    WHERE status='consumed';

-- Read target and use history under the same scope fence as reserve/dispatch.
CREATE FUNCTION writ_ledger.m4_revoke_target(t text,p text,s text,g text,e bigint,k text,id text,i text)
RETURNS TABLE(record text,withdrawn boolean,owner_issuer text,owner_subject text,use_state text,
    rp_id text,origin text,channel text,now_s bigint,now_ns integer,new_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE can_read_global boolean;
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    -- All writers acquire their project fence first. A global withdrawal then
    -- orders against active M4 actor and grant reads in every admitted scope.
    PERFORM FROM writ_ledger.m4_identity_fence WHERE singleton FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 global identity fence unavailable'; END IF;
    SELECT f.rp_id,f.origin,f.channel,z.floor_s,z.floor_ns,gen_random_uuid()::text
        INTO STRICT rp_id,origin,channel,now_s,now_ns,new_id
        FROM writ_ledger.m4_profile f JOIN writ_ledger.time_floor z USING(tenant,project)
        WHERE (f.tenant,f.project)=(t,p);
    can_read_global:=EXISTS(SELECT FROM writ_ledger.m4_approver_role r
        WHERE (r.tenant,r.project,r.permission,r.global_scope,r.withdrawn)=(t,p,'revoker',true,false)
        AND NOT writ_ledger.m4_identity_revoked('subject',r.subject,r.issuer)
        AND NOT writ_ledger.m4_identity_revoked('role',r.assignment,''));
    use_state:='unused';
    IF k='grant' THEN
        SELECT jsonb_build_object('binding',c.binding,'label',m4_revoke_target.id,'expires_at',c.grant_expires)::text,
            c.withdrawn,c.issuer,c.subject,CASE WHEN u.idempotency_key IS NULL THEN 'unused'
                    WHEN rc.status='reserved' THEN 'reserved' ELSE 'after_dispatch' END
            INTO record,withdrawn,owner_issuer,owner_subject,use_state
            FROM writ_ledger.m4_challenge c
            LEFT JOIN writ_ledger.m4_grant_use u ON (u.tenant,u.project,u.grant_label)=(t,p,m4_revoke_target.id)
            LEFT JOIN writ_ledger.execution_receipt rc ON (rc.tenant,rc.project,rc.idempotency_key)=(t,p,u.idempotency_key)
            WHERE (c.tenant,c.project,c.status,c.operation)=(t,p,'consumed','approve')
              AND m4_revoke_target.id='approval/'||c.request_id AND c.binding IS NOT NULL;
    ELSIF k='role' THEN
        SELECT jsonb_build_object('assignment_id',r.assignment,'permission',r.permission,'granted_at',r.granted_at,'kind','human',
            'subject',jsonb_build_object('issuer',r.issuer,'subject',r.subject),'tenant_id',CASE WHEN r.global_scope THEN '*' ELSE r.tenant END,
            'project_id',CASE WHEN r.global_scope THEN '*' ELSE r.project END)::text,r.withdrawn
            INTO record,withdrawn FROM writ_ledger.m4_approver_role r WHERE r.assignment=id AND ((r.tenant,r.project)=(t,p) OR can_read_global);
    ELSIF k='subject' THEN
        SELECT jsonb_build_object('kind','human','subject',jsonb_build_object('issuer',h.issuer,'subject',h.subject))::text,h.withdrawn
            INTO record,withdrawn FROM writ_ledger.m4_human h WHERE (h.issuer,h.subject)=(i,id) AND ((h.tenant,h.project)=(t,p) OR can_read_global)
            ORDER BY (h.tenant,h.project)=(t,p) DESC LIMIT 1;
    ELSIF k='credential' THEN
        SELECT jsonb_build_object('credential_id',c.credential,'subject',jsonb_build_object('issuer',c.issuer,'subject',c.subject))::text,c.withdrawn
            INTO record,withdrawn FROM writ_ledger.m4_passkey c WHERE c.credential=id AND ((c.tenant,c.project)=(t,p) OR can_read_global);
    END IF;
    IF record IS NOT NULL THEN
        withdrawn:=withdrawn OR writ_ledger.m4_identity_revoked(k,id,i);
        RETURN NEXT;
    END IF;
END $$;

CREATE FUNCTION writ_ledger.m4_revoke_issue(t text,p text,s text,g text,e bigint,ch text,
    i text,h text,assn text,k text,id text,ti text,reason text,digest text,idem text,creds text[],
    state bytea,sd text,issued text,expires text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    INSERT INTO writ_ledger.m4_revocation(id,tenant,project,issued_epoch,issuer,subject,assignment,kind,target,target_issuer,
        reason,context_digest,rp_id,origin,channel,key,allowed,state,state_digest,issued_at,expires_at)
        SELECT ch,t,p,e,i,h,assn,k,id,ti,reason,digest,f.rp_id,f.origin,f.channel,idem,creds,state,sd,issued,expires
        FROM writ_ledger.m4_profile f WHERE (f.tenant,f.project)=(t,p);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 revocation challenge missing'; END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval','revocation_challenge_issued',issued,ch);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 revocation audit missing'; END IF;
END $$;
CREATE FUNCTION writ_ledger.m4_revoke_read(t text,p text,s text,g text,e bigint,ch text)
RETURNS SETOF writ_ledger.m4_revocation LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT r.* FROM writ_ledger.m4_revocation r WHERE (r.tenant,r.project,r.id)=(t,p,ch);
END $$;
CREATE FUNCTION writ_ledger.m4_revoke_refuse(t text,p text,s text,g text,e bigint,ch text,why text,at_time text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    IF EXISTS(SELECT FROM writ_ledger.m4_revocation r WHERE (r.tenant,r.project,r.id,r.status)=(t,p,ch,'issued')) THEN
        UPDATE writ_ledger.m4_revocation SET status='refused',refusal=why WHERE (tenant,project,id,status)=(t,p,ch,'issued');
        IF NOT FOUND THEN RAISE EXCEPTION 'M4 revocation refusal missing'; END IF;
    END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'refusal',why,at_time,ch);
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 revocation refusal audit missing'; END IF;
END $$;
CREATE FUNCTION writ_ledger.m4_revoke_commit(t text,p text,s text,g text,e bigint,ch text,
    cred text,at_time text,rd text,material_update bytea)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c writ_ledger.m4_revocation; live record; seq bigint;
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    SELECT r.* INTO STRICT c FROM writ_ledger.m4_revocation r
        WHERE (r.tenant,r.project,r.issued_epoch,r.id,r.status)=(t,p,e,ch,'issued');
    SELECT * INTO STRICT live FROM writ_ledger.m4_revoke_target(t,p,s,g,e,c.kind,c.target,c.target_issuer);
    IF live.withdrawn OR (cred=ANY(c.allowed)) IS DISTINCT FROM true OR NOT EXISTS(
        SELECT FROM writ_ledger.m4_approver_role a JOIN writ_ledger.m4_human h USING(tenant,project,issuer,subject)
        JOIN writ_ledger.m4_passkey k USING(tenant,project,issuer,subject)
        WHERE (a.tenant,a.project,a.issuer,a.subject,a.assignment,k.credential)=(t,p,c.issuer,c.subject,c.assignment,cred)
        AND NOT(a.withdrawn OR h.withdrawn OR k.withdrawn)
        AND NOT writ_ledger.m4_identity_revoked('subject',h.subject,h.issuer)
        AND NOT writ_ledger.m4_identity_revoked('role',a.assignment,'')
        AND NOT writ_ledger.m4_identity_revoked('credential',k.credential,'')
        AND ((a.permission='revoker' AND (c.kind='grant' OR a.global_scope)) OR
          (a.permission='approver' AND c.kind='grant' AND (live.owner_issuer,live.owner_subject,live.use_state)=(c.issuer,c.subject,'unused'))))
        THEN RAISE EXCEPTION 'M4 revocation permission unavailable'; END IF;
    IF material_update IS NOT NULL THEN
        UPDATE writ_ledger.m4_passkey SET material=material_update WHERE (tenant,project,issuer,subject,credential,withdrawn)=(t,p,c.issuer,c.subject,cred,false);
        IF NOT FOUND THEN RAISE EXCEPTION 'M4 credential unavailable'; END IF;
    END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval','revoked',at_time,ch) RETURNING sequence INTO STRICT seq;
    UPDATE writ_ledger.m4_revocation SET status='consumed',credential=cred,decided_at=at_time, response_digest=rd,
        audit_seq=seq,use_state=live.use_state WHERE (tenant,project,id,status)=(t,p,ch,'issued');
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 revocation consumption missing'; END IF;
    IF c.kind<>'grant' THEN
        INSERT INTO writ_ledger.m4_identity_withdrawal(kind,target,target_issuer,challenge)
        VALUES(c.kind,c.target,c.target_issuer,c.id);
        IF NOT FOUND THEN RAISE EXCEPTION 'M4 global identity withdrawal missing'; END IF;
    END IF;
    CASE c.kind
    WHEN 'grant' THEN UPDATE writ_ledger.m4_challenge SET withdrawn=true WHERE
        (tenant,project,status,operation,withdrawn)=(t,p,'consumed','approve',false) AND c.target='approval/'||request_id;
    WHEN 'role' THEN UPDATE writ_ledger.m4_approver_role SET withdrawn=true WHERE
        (tenant,project,assignment,withdrawn)=(t,p,c.target,false);
    WHEN 'credential' THEN UPDATE writ_ledger.m4_passkey SET withdrawn=true WHERE
        (tenant,project,credential,withdrawn)=(t,p,c.target,false);
    WHEN 'subject' THEN UPDATE writ_ledger.m4_human SET withdrawn=true WHERE
        (tenant,project,issuer,subject,withdrawn)=(t,p,c.target_issuer,c.target,false);
    END CASE;
    IF NOT FOUND AND c.kind='grant' THEN RAISE EXCEPTION 'M4 target withdrawal missing'; END IF;
END $$;

-- Retain the original actor and ceremony records. The passkey verifier alone
-- updates credential material (e.g. counters) during a live M4 ceremony.
CREATE FUNCTION writ_ledger.protect_m4_history() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE previous jsonb:=to_jsonb(OLD); changed jsonb:=to_jsonb(NEW); ignored text[];
    k text; target_id text; ti text:='';
BEGIN
    IF TG_OP='DELETE' OR TG_TABLE_NAME='m4_identity_withdrawal' THEN RAISE EXCEPTION 'M4 history is permanent'; END IF;
    CASE TG_TABLE_NAME
        WHEN 'm4_human' THEN k:='subject'; target_id:=previous->>'subject'; ti:=previous->>'issuer'; ignored:=ARRAY['withdrawn'];
        WHEN 'm4_approver_role' THEN k:='role'; target_id:=previous->>'assignment'; ignored:=ARRAY['withdrawn'];
        WHEN 'm4_passkey' THEN k:='credential'; target_id:=previous->>'credential'; ignored:=ARRAY['withdrawn','material'];
        WHEN 'm4_challenge' THEN k:='grant'; target_id:='approval/'||(previous->>'request_id');
            IF previous->>'status'='issued' THEN ignored:=ARRAY['status','credential','refusal','decided_at','binding','grant_expires','audit_seq'];
            ELSE ignored:=ARRAY['withdrawn']; END IF;
        WHEN 'm4_revocation' THEN
            IF previous->>'status'='issued' AND changed->>'status' IN ('refused','consumed') AND
                previous-ARRAY['status','refusal','credential','decided_at','response_digest','audit_seq','use_state'] =
                changed-ARRAY['status','refusal','credential','decided_at','response_digest','audit_seq','use_state'] THEN RETURN NEW; END IF;
            RAISE EXCEPTION 'M4 revocation history is permanent';
    END CASE;
    IF (previous-ignored) IS DISTINCT FROM (changed-ignored) OR (OLD.withdrawn AND NOT NEW.withdrawn) THEN
        RAISE EXCEPTION 'M4 history is permanent';
    END IF;
    IF NOT OLD.withdrawn AND NEW.withdrawn AND NOT EXISTS (SELECT FROM writ_ledger.m4_revocation r
        WHERE (r.tenant,r.project,r.kind,r.target,r.target_issuer,r.status)=(OLD.tenant,OLD.project,k,target_id,ti,'consumed')) THEN
        RAISE EXCEPTION 'M4 withdrawal needs a committed revocation'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER m4_global_history BEFORE UPDATE OR DELETE ON writ_ledger.m4_identity_withdrawal FOR EACH ROW EXECUTE FUNCTION writ_ledger.protect_m4_history();
CREATE TRIGGER m4_human_history BEFORE UPDATE OR DELETE ON writ_ledger.m4_human FOR EACH ROW EXECUTE FUNCTION writ_ledger.protect_m4_history();
CREATE TRIGGER m4_role_history BEFORE UPDATE OR DELETE ON writ_ledger.m4_approver_role FOR EACH ROW EXECUTE FUNCTION writ_ledger.protect_m4_history();
CREATE TRIGGER m4_passkey_history BEFORE UPDATE OR DELETE ON writ_ledger.m4_passkey FOR EACH ROW EXECUTE FUNCTION writ_ledger.protect_m4_history();
CREATE TRIGGER m4_challenge_history BEFORE UPDATE OR DELETE ON writ_ledger.m4_challenge FOR EACH ROW EXECUTE FUNCTION writ_ledger.protect_m4_history();
CREATE TRIGGER m4_revocation_history BEFORE UPDATE OR DELETE ON writ_ledger.m4_revocation FOR EACH ROW EXECUTE FUNCTION writ_ledger.protect_m4_history();

REVOKE ALL ON FUNCTION writ_ledger.m4_actor(text,text,text,text,bigint,text,text), writ_ledger.protect_m4_history(), writ_ledger.m4_permission_actor(text,text,text,text,bigint,text,text,text),
 writ_ledger.m4_revoke_target(text,text,text,text,bigint,text,text,text),
 writ_ledger.m4_revoke_issue(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text[],bytea,text,text,text),
 writ_ledger.m4_revoke_read(text,text,text,text,bigint,text), writ_ledger.m4_revoke_refuse(text,text,text,text,bigint,text,text,text),
 writ_ledger.m4_revoke_commit(text,text,text,text,bigint,text,text,text,text,bytea) FROM PUBLIC;
COMMIT;
