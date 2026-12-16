-- D-043 ordinary signoff. Only the broker records verified source contexts.
-- Only the configured M4 process can verify a challenge and sign one.
BEGIN;
CREATE TABLE writ_ledger.signoff_source (
    tenant text NOT NULL, project text NOT NULL, signoff text NOT NULL, fingerprint text NOT NULL,
    workflow text NOT NULL, record_id text NOT NULL, criterion text NOT NULL, from_state text NOT NULL,
    to_state text NOT NULL, revision bigint NOT NULL, issuer text NOT NULL, requester text NOT NULL,
    agent text, deadline text NOT NULL, source_doc jsonb,
    PRIMARY KEY(tenant,project,signoff,fingerprint),
    FOREIGN KEY(tenant,project,workflow,revision) REFERENCES writ_ledger.workflow_revision
);
ALTER TABLE writ_ledger.m4_approver_role DROP CONSTRAINT m4_approver_role_permission_check,
    ADD CHECK(permission IN ('approver','revoker','signoff_authority'));
CREATE TABLE writ_ledger.signoff_challenge (
    id text PRIMARY KEY, tenant text NOT NULL, project text NOT NULL, signoff text NOT NULL,
    issuer text NOT NULL, subject text NOT NULL, assignment text NOT NULL REFERENCES writ_ledger.m4_approver_role,
    epoch bigint NOT NULL, rp_id text NOT NULL, origin text NOT NULL, channel text NOT NULL,
    displayed text NOT NULL, key text NOT NULL, allowed text[] NOT NULL, state bytea NOT NULL,
    state_digest text NOT NULL UNIQUE, issued_at text NOT NULL, expires_at text NOT NULL, status text NOT NULL DEFAULT 'issued'
        CHECK(status IN ('issued','consumed','refused')),
    credential text REFERENCES writ_ledger.m4_passkey, response_digest text, decided_at text,
    audit_seq bigint UNIQUE REFERENCES writ_ledger.audit_event,
    FOREIGN KEY(tenant,project,issuer,subject) REFERENCES writ_ledger.m4_human,
    CHECK((status='consumed')=(credential IS NOT NULL AND response_digest IS NOT NULL AND decided_at IS NOT NULL AND audit_seq IS NOT NULL))
);
CREATE TRIGGER m4_id AFTER INSERT ON writ_ledger.signoff_challenge FOR EACH ROW EXECUTE FUNCTION writ_ledger.m4_remember_challenge();
CREATE UNIQUE INDEX signoff_signed_once ON writ_ledger.signoff_challenge(signoff) WHERE status='consumed';
CREATE TABLE writ_ledger.signoff_use (
    signoff text PRIMARY KEY, challenge text NOT NULL UNIQUE REFERENCES writ_ledger.signoff_challenge,
    record_id text NOT NULL REFERENCES writ_ledger.promotion_receipt(record_id),
    signed_sha bytea NOT NULL CHECK(octet_length(signed_sha)=32)
);

CREATE FUNCTION writ_ledger.keep_signoff_challenge() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE mutable text[]:=ARRAY['status','credential','response_digest','decided_at','audit_seq'];
BEGIN
    IF TG_OP='UPDATE' AND OLD.status='issued' AND NEW.status IN ('consumed','refused')
        AND (to_jsonb(OLD)-mutable)=(to_jsonb(NEW)-mutable) THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'signoff challenge history is permanent';
END $$;
CREATE TRIGGER signoff_challenge_history BEFORE UPDATE OR DELETE ON writ_ledger.signoff_challenge
    FOR EACH ROW EXECUTE FUNCTION writ_ledger.keep_signoff_challenge();
REVOKE ALL ON FUNCTION writ_ledger.keep_signoff_challenge() FROM PUBLIC;

CREATE FUNCTION writ_ledger.signoff_broker(t text,p text,s text,g text,e bigint) RETURNS boolean
LANGUAGE sql VOLATILE SET search_path=pg_catalog AS $$
    SELECT e IS NOT NULL AND current_setting('transaction_isolation')='read committed'
        AND writ_ledger.current_epoch(t,p,s,g,true) IS NOT DISTINCT FROM e
        AND EXISTS(SELECT FROM writ_ledger.promotion_broker b WHERE (b.tenant,b.project,b.login_role)=(t,p,session_user::regrole) FOR SHARE)
$$;

CREATE FUNCTION writ_ledger.record_signoff_source(t text,p text,s text,g text,e bigint,id text,fp text,
    w text,rec text,c text,src text,dst text,rev bigint,i text,req text,a text,until_at text,seal text,seal_material text,rec_key text,rec_material text,governed text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE proof jsonb:=governed::jsonb; doc jsonb:=proof->'source'; raw jsonb; body text:=proof->>'envelope';
BEGIN
    IF NOT writ_ledger.signoff_broker(t,p,s,g,e) THEN RAISE EXCEPTION 'signoff broker required'; END IF;
    IF governed IS NULL THEN
        IF NOT EXISTS(SELECT FROM writ_ledger.m4_profile f WHERE (f.tenant,f.project,f.ordinary_realm)=(t,p,i))
            OR EXISTS(SELECT FROM writ_ledger.session_authority sa WHERE (sa.tenant,sa.project,sa.binding->>'realm')=(t,p,i))
            THEN RAISE EXCEPTION 'ordinary signoff realm required'; END IF;
    ELSE
        raw:=writ_ledger.session_transition_action(t,p,s,g,e,seal,seal_material,body::jsonb,proof,NULL);
        IF doc->>'contract' IS DISTINCT FROM 'writ-signoff-source/1'
            OR body::jsonb->>'contract' IS DISTINCT FROM 'writ-delegated-action/2'
            OR (doc->>'signatures' ~ '^sha256:[0-9a-f]{64}$') IS DISTINCT FROM true
            OR (doc#>'{lineage,binding}',doc#>'{lineage,members}') IS DISTINCT FROM (body::jsonb->'authority',body::jsonb->'members')
            OR fp IS DISTINCT FROM 'sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex')
            OR (raw#>>'{principal,verified_by}',raw#>>'{principal,id}',raw->>'agent_id',raw#>>'{action,attributes,acceptance_record_id}',
                raw#>>'{action,attributes,from_state}',raw#>>'{action,attributes,to_state}',writ_ledger.action_workflow(t,p,raw))
                IS DISTINCT FROM (i,req,a,rec,src,dst,w)
            THEN RAISE EXCEPTION 'signoff source binding mismatch'; END IF;
    END IF;
    IF NOT EXISTS(SELECT FROM writ_ledger.key_revoked(t,p,s,g,e,seal,seal_material) v WHERE v.revoked=false)
        OR NOT EXISTS(SELECT FROM writ_ledger.key_registry k WHERE (k.key_id,k.purpose,k.material_digest)=(seal,'ingress',seal_material))
        OR NOT EXISTS(SELECT FROM writ_ledger.promotion_key_current(t,p,s,g,e,'acceptance-record/'||rec_key,rec_material) k WHERE k.active)
        THEN RAISE EXCEPTION 'signoff source signing key unavailable'; END IF;
    INSERT INTO writ_ledger.signoff_source VALUES(t,p,id,fp,w,rec,c,src,dst,rev,i,req,a,until_at,doc)
        ON CONFLICT DO NOTHING;
    IF NOT FOUND AND NOT EXISTS(SELECT FROM writ_ledger.signoff_source x WHERE
        (x.tenant,x.project,x.signoff,x.fingerprint,x.workflow,x.record_id,x.criterion,x.from_state,x.to_state,
         x.revision,x.issuer,x.requester,x.agent,x.deadline,x.source_doc) IS NOT DISTINCT FROM (t,p,id,fp,w,rec,c,src,dst,rev,i,req,a,until_at,doc))
        THEN RAISE EXCEPTION 'inconsistent signoff source'; END IF;
END $$;

-- Read the complete authoritative exclusion history. Rust applies same_subject
-- (including its Unicode case matching) to linked identities.
CREATE FUNCTION writ_ledger.signoff_context(t text,p text,s text,g text,e bigint,id text)
RETURNS TABLE(sources text,workflow text,policy text,artifacts text,policies text,links text,
    rp_id text,origin text,channel text,now_s bigint,now_ns integer,new_id text,signed boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE w text;
BEGIN
    IF NOT (writ_ledger.m4_guard(t,p,s,g,e) OR writ_ledger.signoff_broker(t,p,s,g,e)) THEN RAISE EXCEPTION 'signoff scope unavailable'; END IF;
    PERFORM FROM writ_ledger.m4_identity_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 identity fence unavailable'; END IF;
    SELECT jsonb_agg(to_jsonb(x) ORDER BY x.fingerprint)::text,min(x.workflow) INTO sources,w
        FROM writ_ledger.signoff_source x WHERE (x.tenant,x.project,x.signoff)=(t,p,id);
    IF EXISTS(SELECT FROM writ_ledger.signoff_source x JOIN writ_ledger.session_authority a USING(tenant,project)
        WHERE (x.tenant,x.project,x.signoff,x.issuer)=(t,p,id,a.binding->>'realm') AND x.source_doc IS NULL)
        THEN RAISE EXCEPTION 'historical source requires current verified lineage'; END IF;
    IF sources IS NULL THEN RETURN; END IF;
    SELECT to_jsonb(r)::text INTO STRICT workflow FROM writ_ledger.workflow_revision r WHERE
        (r.tenant,r.project,r.workflow)=(t,p,w) ORDER BY r.revision DESC LIMIT 1;
    SELECT r.requirements INTO STRICT policy FROM writ_ledger.acceptance_policy_revision r WHERE
        (r.tenant,r.project)=(t,p) ORDER BY r.revision DESC LIMIT 1;
    SELECT coalesce(jsonb_agg(jsonb_build_array(r.issuer,r.operator_id)),'[]')::text INTO artifacts
        FROM writ_ledger.workflow_revision r WHERE (r.tenant,r.project,r.workflow)=(t,p,w)
        AND NOT EXISTS(SELECT FROM writ_ledger.promotion_receipt pr WHERE (pr.tenant,pr.project,pr.workflow,pr.revision)=(t,p,w,r.revision));
    SELECT coalesce(jsonb_agg(jsonb_build_array(r.issuer,r.operator_id)),'[]')::text INTO policies
        FROM writ_ledger.acceptance_policy_revision r WHERE (r.tenant,r.project)=(t,p);
    SELECT coalesce(jsonb_agg(jsonb_build_array(h.issuer,h.subject,h.linked_issuers,h.linked_subjects)),'[]')::text INTO links
        FROM writ_ledger.m4_human h WHERE (h.tenant,h.project)=(t,p);
    SELECT f.rp_id,f.origin,f.channel,z.floor_s,z.floor_ns,gen_random_uuid()::text
        INTO STRICT rp_id,origin,channel,now_s,now_ns,new_id FROM writ_ledger.m4_profile f JOIN writ_ledger.time_floor z USING(tenant,project)
        WHERE (f.tenant,f.project)=(t,p);
    signed:=EXISTS(SELECT FROM writ_ledger.signoff_challenge c WHERE (c.tenant,c.project,c.signoff,c.status)=(t,p,signoff_context.id,'consumed'));
    RETURN NEXT;
END $$;

-- A later authenticated source may have shortened the deadline since the signer acted.
CREATE FUNCTION writ_ledger.signoff_sources_fresh(t text,p text,s text,g text,e bigint,ids text[],at_time text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.signoff_broker(t,p,s,g,e) THEN RAISE EXCEPTION 'signoff broker required'; END IF;
    RETURN at_time IS NOT NULL AND NOT EXISTS(SELECT FROM unnest(ids) AS n(id) WHERE
        NOT EXISTS(SELECT FROM writ_ledger.signoff_source x WHERE (x.tenant,x.project,x.signoff)=(t,p,n.id))
        OR EXISTS(SELECT FROM writ_ledger.signoff_source x WHERE (x.tenant,x.project,x.signoff)=(t,p,n.id)
            AND writ_ledger.approval_instant(x.deadline)<=writ_ledger.approval_instant(at_time)));
END $$;
REVOKE ALL ON FUNCTION writ_ledger.signoff_sources_fresh(text,text,text,text,bigint,text[],text) FROM PUBLIC;

CREATE FUNCTION writ_ledger.signoff_issue(t text,p text,s text,g text,e bigint,ch text,id text,
    i text,h text,assn text,doc text,idem text,creds text[],st bytea,issued text,expires text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    INSERT INTO writ_ledger.signoff_challenge(id,tenant,project,signoff,issuer,subject,assignment,epoch,rp_id,origin,channel,
        displayed,key,allowed,state,state_digest,issued_at,expires_at)
        SELECT ch,t,p,id,i,h,assn,e,f.rp_id,f.origin,f.channel,doc,idem,creds,st,'sha256:'||encode(sha256(st),'hex'),issued,expires
        FROM writ_ledger.m4_profile f WHERE (f.tenant,f.project)=(t,p)
        AND NOT EXISTS(SELECT FROM writ_ledger.signoff_challenge c WHERE c.signoff=signoff_issue.id AND c.status='consumed');
    IF NOT FOUND THEN RAISE EXCEPTION 'signoff unavailable'; END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval','signoff_challenge_issued',issued,ch);
    IF NOT FOUND THEN RAISE EXCEPTION 'signoff challenge audit unavailable'; END IF;
END $$;
CREATE FUNCTION writ_ledger.signoff_read(t text,p text,s text,g text,e bigint,ch text)
RETURNS SETOF writ_ledger.signoff_challenge LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT c.* FROM writ_ledger.signoff_challenge c WHERE (c.tenant,c.project,c.id)=(t,p,ch)
        AND (c.status<>'consumed' OR EXISTS(SELECT FROM writ_ledger.audit_event a
            WHERE (a.tenant,a.project,a.sequence,a.epoch,a.event_class,a.operator_id,a.code,a.effective)=
                (t,p,c.audit_seq,c.epoch,'approval',c.id,'signed_off',c.decided_at)));
END $$;

CREATE FUNCTION writ_ledger.signoff_refuse(t text,p text,s text,g text,e bigint,ch text,why text,at_time text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    UPDATE writ_ledger.signoff_challenge SET status='refused' WHERE (tenant,project,id,status)=(t,p,ch,'issued');
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'refusal',why,at_time,ch);
    IF NOT FOUND THEN RAISE EXCEPTION 'signoff refusal audit unavailable'; END IF;
END $$;

CREATE FUNCTION writ_ledger.signoff_commit(t text,p text,s text,g text,e bigint,ch text,cred text,
    rd text,at_time text,material_update bytea) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c writ_ledger.signoff_challenge; seq bigint;
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RAISE EXCEPTION 'M4 authority unavailable'; END IF;
    SELECT * INTO STRICT c FROM writ_ledger.signoff_challenge a WHERE (a.tenant,a.project,a.epoch,a.id,a.status)=(t,p,e,ch,'issued');
    IF NOT EXISTS(SELECT FROM writ_ledger.m4_permission_actor(t,p,s,g,e,c.issuer,c.subject,'signoff_authority') a
        WHERE (a.assignment,a.credential)=(c.assignment,cred)) OR (cred=ANY(c.allowed)) IS DISTINCT FROM true
        THEN RAISE EXCEPTION 'signoff role or credential unavailable'; END IF;
    IF material_update IS NOT NULL THEN
        UPDATE writ_ledger.m4_passkey SET material=material_update WHERE (tenant,project,issuer,subject,credential,withdrawn)=(t,p,c.issuer,c.subject,cred,false);
        IF NOT FOUND THEN RAISE EXCEPTION 'signoff credential unavailable'; END IF;
    END IF;
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,effective,operator_id)
        VALUES(t,p,e,'approval','signed_off',at_time,ch) RETURNING sequence INTO STRICT seq;
    UPDATE writ_ledger.signoff_challenge SET status='consumed',credential=cred,response_digest=rd,decided_at=at_time,audit_seq=seq
        WHERE (tenant,project,id,status)=(t,p,ch,'issued');
    IF NOT FOUND THEN RAISE EXCEPTION 'signoff decision unavailable'; END IF;
    RETURN seq;
END $$;

-- This read deliberately omits credential material and secret ceremony state.
CREATE FUNCTION writ_ledger.promotion_signoff(t text,p text,s text,g text,e bigint,id text)
RETURNS TABLE(displayed text,issuer text,subject text,credential text,challenge text,decided_at text,
    enrolled_at text,enrolled_by_issuer text,enrolled_by_subject text,linked_issuers text[],linked_subjects text[],
    assignment text,granted_at text,withdrawn boolean,consumed boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.signoff_broker(t,p,s,g,e) THEN RAISE EXCEPTION 'signoff broker required'; END IF;
    PERFORM FROM writ_ledger.m4_identity_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'M4 identity fence unavailable'; END IF;
    RETURN QUERY SELECT c.displayed,c.issuer,c.subject,c.credential,c.id,c.decided_at,
        h.enrolled_at,h.enrolled_by_issuer,h.enrolled_by_subject,h.linked_issuers,h.linked_subjects,
        r.assignment,r.granted_at,h.withdrawn OR r.withdrawn OR k.withdrawn
          OR writ_ledger.m4_identity_revoked('subject',h.subject,h.issuer)
          OR writ_ledger.m4_identity_revoked('role',r.assignment,'') OR writ_ledger.m4_identity_revoked('credential',k.credential,'')
          OR EXISTS(SELECT FROM writ_ledger.m4_revocation v WHERE (v.tenant,v.project,v.kind,v.target,v.status)=(t,p,'signoff',promotion_signoff.id,'consumed')),
        EXISTS(SELECT FROM writ_ledger.signoff_use u WHERE u.signoff=promotion_signoff.id)
        FROM writ_ledger.signoff_challenge c JOIN writ_ledger.m4_human h USING(tenant,project,issuer,subject)
        JOIN writ_ledger.m4_approver_role r USING(tenant,project,issuer,subject,assignment)
        JOIN writ_ledger.m4_passkey k USING(tenant,project,issuer,subject,credential)
        JOIN writ_ledger.m4_profile f ON (f.tenant,f.project,f.rp_id,f.origin,f.channel)=(t,p,c.rp_id,c.origin,c.channel)
        JOIN writ_ledger.audit_event a ON (a.tenant,a.project,a.sequence,a.epoch,a.event_class,a.operator_id,a.code,a.effective)=
            (t,p,c.audit_seq,c.epoch,'approval',c.id,'signed_off',c.decided_at)
        WHERE (c.tenant,c.project,c.signoff,c.status,r.permission)=(t,p,promotion_signoff.id,'consumed','signoff_authority')
        AND c.credential=ANY(c.allowed);
END $$;
REVOKE ALL ON FUNCTION writ_ledger.signoff_broker(text,text,text,text,bigint),
    writ_ledger.record_signoff_source(text,text,text,text,bigint,text,text,text,text,text,text,text,bigint,text,text,text,text,text,text,text,text,text),
    writ_ledger.signoff_context(text,text,text,text,bigint,text),
    writ_ledger.signoff_issue(text,text,text,text,bigint,text,text,text,text,text,text,text,text[],bytea,text,text),
    writ_ledger.signoff_read(text,text,text,text,bigint,text),
    writ_ledger.signoff_refuse(text,text,text,text,bigint,text,text,text),
    writ_ledger.signoff_commit(text,text,text,text,bigint,text,text,text,text,bytea),
    writ_ledger.promotion_signoff(text,text,text,text,bigint,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.promotion_intact(receipt writ_ledger.promotion_receipt)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT EXISTS (SELECT FROM writ_ledger.enterprise_audit_anchor a WHERE
        (a.tenant,a.project,a.kind,a.source_id)=(receipt.tenant,receipt.project,
            CASE WHEN receipt.record_id IS NULL THEN 'ordinary_transition' ELSE 'protected_promotion' END,
            coalesce(receipt.record_id,receipt.fingerprint))
        AND writ_ledger.read_enterprise_fact(a.audit_seq) IS NOT NULL)
        AND writ_ledger.promotion_spend_intact(receipt) AND jsonb_typeof(receipt.evidence->'consumed')='array'
        AND ARRAY(SELECT jsonb_array_elements_text(receipt.evidence->'consumed') ORDER BY 1)=
            ARRAY(SELECT a.attestation_id FROM writ_ledger.promotion_attestation a WHERE a.record_id=receipt.record_id ORDER BY 1)
        AND ARRAY(SELECT jsonb_array_elements_text(coalesce(receipt.evidence->'signed','[]')) ORDER BY 1)=
            ARRAY(SELECT u.signoff FROM writ_ledger.signoff_use u JOIN writ_ledger.signoff_challenge c
              ON (c.signoff,c.id,c.tenant,c.project,c.status)=(u.signoff,u.challenge,receipt.tenant,receipt.project,'consumed')
              JOIN writ_ledger.audit_event a ON (a.sequence,a.tenant,a.project,a.epoch,a.event_class,a.code,a.effective,a.operator_id)=
                  (c.audit_seq,c.tenant,c.project,c.epoch,'approval','signed_off',c.decided_at,c.id)
              WHERE u.record_id=receipt.record_id AND c.displayed::jsonb->>'acceptance_record_id'=receipt.record_id
                AND u.signed_sha=sha256(convert_to(to_jsonb(c)::text,'UTF8')) ORDER BY 1);
$$;

ALTER TABLE writ_ledger.m4_revocation DROP CONSTRAINT m4_revocation_kind_check,
    ADD CHECK(kind IN ('role','subject','credential','grant','signoff')),
    DROP CONSTRAINT m4_revocation_use_state_check,
    ADD CHECK(use_state IN ('unused','reserved','after_dispatch','promoted','consumed'));
CREATE OR REPLACE FUNCTION writ_ledger.m4_revoke_target(t text,p text,s text,g text,e bigint,k text,id text,i text)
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
                    WHEN u.is_promotion THEN 'promoted' WHEN rc.status='reserved' THEN 'reserved' ELSE 'after_dispatch' END
            INTO record,withdrawn,owner_issuer,owner_subject,use_state
            FROM writ_ledger.m4_challenge c
            LEFT JOIN writ_ledger.m4_grant_use u ON (u.tenant,u.project,u.grant_label)=(t,p,m4_revoke_target.id)
            LEFT JOIN writ_ledger.execution_receipt rc ON (rc.tenant,rc.project,rc.idempotency_key)=(t,p,u.idempotency_key)
            WHERE (c.tenant,c.project,c.status,c.operation)=(t,p,'consumed','approve')
              AND m4_revoke_target.id='approval/'||c.request_id AND c.binding IS NOT NULL;
    ELSIF k='signoff' THEN
        SELECT c.displayed,EXISTS(SELECT FROM writ_ledger.m4_revocation v
            WHERE (v.tenant,v.project,v.kind,v.target,v.status)=(t,p,k,m4_revoke_target.id,'consumed')),
            CASE WHEN EXISTS(SELECT FROM writ_ledger.signoff_use u WHERE u.signoff=m4_revoke_target.id) THEN 'consumed' ELSE 'unused' END
            INTO record,withdrawn,use_state FROM writ_ledger.signoff_challenge c
            WHERE (c.tenant,c.project,c.signoff,c.status)=(t,p,m4_revoke_target.id,'consumed');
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
CREATE OR REPLACE FUNCTION writ_ledger.m4_revoke_commit(t text,p text,s text,g text,e bigint,ch text,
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
        AND ((a.permission='revoker' AND (c.kind IN ('grant','signoff') OR a.global_scope)) OR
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
    IF c.kind NOT IN ('grant','signoff') THEN
        INSERT INTO writ_ledger.m4_identity_withdrawal(kind,target,target_issuer,challenge)
        VALUES(c.kind,c.target,c.target_issuer,c.id);
        IF NOT FOUND THEN RAISE EXCEPTION 'M4 global identity withdrawal missing'; END IF;
    END IF;
    CASE c.kind
    WHEN 'signoff' THEN NULL; -- the permanent consumed revocation above is its withdrawal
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
COMMIT;
