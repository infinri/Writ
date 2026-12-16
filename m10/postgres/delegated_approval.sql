-- Pending lineage-bound displays originate only at the admitted broker.
-- The M4 challenge and single-use promotion spend retain their existing owners.
BEGIN;
CREATE TABLE writ_ledger.session_approval (
    request_id text COLLATE "C" PRIMARY KEY REFERENCES writ_ledger.approval_request,
    host_seal_sha text NOT NULL, request_seal_sha text NOT NULL,
    lineage jsonb NOT NULL, context_digest text NOT NULL
);
REVOKE ALL ON writ_ledger.session_approval FROM PUBLIC;
CREATE FUNCTION writ_ledger.record_session_approval(t text,p text,s text,g text,e bigint,
    host_key text,host_material text,body text,decision text,context_body text,host_seal_sha text)
RETURNS TABLE(epoch bigint,context text,created_at text,expires_at text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
<<request_owner>>
DECLARE audit jsonb:=decision::jsonb; display jsonb:=context_body::jsonb; envelope jsonb:=body::jsonb;
    raw jsonb; policy text; lineage jsonb:=display->'delegation_chain'; req text:=display->>'request_id';
    fp text:='sha256:'||encode(sha256(convert_to(body,'UTF8')),'hex'); seq bigint;
    ctx_sha text:='sha256:'||encode(sha256(convert_to(context_body,'UTF8')),'hex');
BEGIN
    epoch:=writ_ledger.current_epoch(t,p,s,g,true);
    IF epoch IS DISTINCT FROM e OR epoch IS NULL THEN RETURN NEXT; RETURN; END IF;
    IF NOT EXISTS (SELECT FROM writ_ledger.promotion_broker b WHERE (b.tenant,b.project,b.login_role)=(t,p,session_user::regrole))
        OR NOT EXISTS (SELECT FROM writ_ledger.read_sealed_receipt(t,p,s,g,e,host_key,host_material,NULL,NULL,NULL) k WHERE k.seal_current)
        THEN RAISE EXCEPTION 'session approval broker required'; END IF;
    raw:=writ_ledger.session_transition_action(t,p,s,g,e,host_key,host_material,envelope,jsonb_build_object('delegation',audit),NULL);
    SELECT a.bundle_sha INTO policy FROM writ_ledger.authorization_revision a WHERE (a.tenant,a.project)=(t,p) ORDER BY a.revision DESC LIMIT 1;
    IF envelope->>'contract' IS DISTINCT FROM 'writ-delegated-action/2' OR policy IS NULL
        OR (display->>'context',display->>'tenant_id',display->>'project_id',display->>'request_fingerprint',
            display->>'policy_bundle_sha',display->'action',display#>>'{requester,issuer}',display#>>'{requester,subject}',
            display#>>'{agent,issuer}',display#>>'{agent,subject}') IS DISTINCT FROM
            ('writ.approval-request-context.v2'::text,t,p,fp,policy,raw->'action',raw#>>'{principal,verified_by}',raw#>>'{principal,id}',
            raw#>>'{principal,verified_by}',raw->>'agent_id')
        OR (lineage->>'contract',lineage->'binding',lineage->'members',lineage->>'lineage') IS DISTINCT FROM
            ('writ-approval-lineage/1'::text,envelope->'authority',envelope->'members',audit->>'lineage')
        OR NOT writ_ledger.valid_approval_window(display->>'created_at',display->>'expires_at')
        OR req !~ '^delegated-[0-9a-f]{64}$' OR display->>'kernel_reference' IS NULL
        THEN RAISE EXCEPTION 'incorrect delegated pending context'; END IF;
    INSERT INTO writ_ledger.approval_request VALUES(req,t,p,context_body,ctx_sha,display->>'created_at',display->>'expires_at','pending')
        ON CONFLICT (request_id) DO NOTHING;
    IF FOUND THEN
        INSERT INTO writ_ledger.audit_event (tenant,project,epoch,event_class,code,effective)
            VALUES(t,p,e,'approval','request_created',display->>'created_at') RETURNING sequence INTO STRICT seq;
        INSERT INTO writ_ledger.approval_request_event VALUES(seq,req,fp,policy,'writ-provenance-2');
        INSERT INTO writ_ledger.session_approval VALUES(req,host_seal_sha,audit->>'request_seal_sha',lineage,ctx_sha);
    END IF;
    SELECT a.context,a.created_at,a.expires_at INTO STRICT context,created_at,expires_at
        FROM writ_ledger.approval_request a JOIN writ_ledger.session_approval q USING(request_id)
        JOIN writ_ledger.approval_request_event v USING(request_id)
        WHERE (a.tenant,a.project,a.request_id,a.context_fingerprint,q.host_seal_sha,q.request_seal_sha,q.lineage,v.request_fingerprint,v.policy_bundle_sha)=
              (t,p,req,q.context_digest,record_session_approval.host_seal_sha,audit->>'request_seal_sha',request_owner.lineage,fp,policy);
    RETURN NEXT;
END;
$$;
CREATE FUNCTION writ_ledger.session_approval_context(t text,p text,s text,g text,e bigint,req text,host_sha text,request_sha text)
RETURNS TABLE(context text,status text,rp_id text,origin text,channel text,now_s bigint,now_ns integer,new_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT a.context,a.status,f.rp_id,f.origin,f.channel,z.floor_s,z.floor_ns,gen_random_uuid()::text
        FROM writ_ledger.session_approval q JOIN writ_ledger.approval_request a USING(request_id)
        JOIN writ_ledger.approval_request_event v USING(request_id) JOIN writ_ledger.time_floor z USING(tenant,project)
        JOIN writ_ledger.m4_profile f USING(tenant,project)
        WHERE (a.tenant,a.project,a.request_id,q.host_seal_sha,q.request_seal_sha,q.context_digest,q.lineage)=
            (t,p,req,host_sha,request_sha,a.context_fingerprint,a.context::jsonb->'delegation_chain')
        AND a.context_fingerprint='sha256:'||encode(sha256(convert_to(a.context,'UTF8')),'hex');
END;
$$;
CREATE FUNCTION writ_ledger.session_approval_display(t text,p text,s text,g text,e bigint,req text)
RETURNS TABLE(context text,status text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT a.context,a.status FROM writ_ledger.session_approval q
        JOIN writ_ledger.approval_request a USING(request_id) JOIN writ_ledger.approval_request_event v USING(request_id)
        WHERE (a.tenant,a.project,a.request_id,q.context_digest,q.lineage)=
            (t,p,req,a.context_fingerprint,a.context::jsonb->'delegation_chain')
        AND a.context_fingerprint='sha256:'||encode(sha256(convert_to(a.context,'UTF8')),'hex');
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.session_approval_display(text,text,text,text,bigint,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION writ_ledger.m4_inbox_ids(t text,p text,s text,g text,e bigint,cursor_id text)
RETURNS TABLE(request_id text) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT writ_ledger.m4_guard(t,p,s,g,e) THEN RETURN; END IF;
    RETURN QUERY SELECT a.request_id FROM writ_ledger.approval_request a
        JOIN writ_ledger.approval_request_event v USING(request_id)
        JOIN writ_ledger.m4_profile f USING(tenant,project)
        WHERE (a.tenant,a.project,a.status)=(t,p,'pending') AND a.request_id>cursor_id
        AND ((a.context::jsonb #>> '{requester,issuer}'=f.ordinary_realm
        AND writ_ledger.is_ordinary_approval_context(a.context,a.context_fingerprint,
            a.request_id,t,p,a.created_at,a.expires_at,v.request_fingerprint,v.policy_bundle_sha))
            OR EXISTS (SELECT FROM writ_ledger.session_approval q WHERE q.request_id=a.request_id
                AND q.context_digest=a.context_fingerprint AND q.lineage=a.context::jsonb->'delegation_chain'
                AND q.context_digest='sha256:'||encode(sha256(convert_to(a.context,'UTF8')),'hex')))
        ORDER BY a.request_id LIMIT 51;
END $$;
CREATE FUNCTION writ_ledger.check_session_transition_grant(t text,p text,label text,raw jsonb,fp text,bundle text,expected text,observed text,proof jsonb)
RETURNS TABLE(outcome text,grant_expires_at text)
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE grant_row record; floor_ns numeric;
BEGIN
    PERFORM FROM writ_ledger.m4_identity_fence i WHERE i.singleton FOR SHARE;
    IF NOT FOUND THEN outcome:='authority'; RETURN NEXT; RETURN; END IF;
    SELECT c.*, a.context AS display,q.lineage,h.linked_issuers,h.linked_subjects,
        (c.withdrawn OR h.withdrawn OR k.withdrawn OR r.withdrawn OR r.permission<>'approver' OR
            (c.rp_id,c.origin,c.channel) IS DISTINCT FROM (f.rp_id,f.origin,f.channel) OR
            writ_ledger.m4_identity_revoked('subject',c.subject,c.issuer) OR writ_ledger.m4_identity_revoked('credential',c.credential,'') OR
            writ_ledger.m4_identity_revoked('role',c.assignment,'')) AS revoked INTO grant_row
        FROM writ_ledger.m4_challenge c JOIN writ_ledger.approval_request a USING(tenant,project,request_id)
        JOIN writ_ledger.approval_request_event v USING(request_id) JOIN writ_ledger.session_approval q USING(request_id)
        JOIN writ_ledger.m4_profile f USING(tenant,project) JOIN writ_ledger.m4_human h USING(tenant,project,issuer,subject)
        JOIN writ_ledger.m4_passkey k USING(tenant,project,issuer,subject,credential)
        JOIN writ_ledger.m4_approver_role r USING(tenant,project,issuer,subject,assignment)
        JOIN writ_ledger.audit_event ev ON (ev.sequence,ev.tenant,ev.project,ev.operator_id,ev.code)=(c.audit_seq,t,p,c.id,'approved')
        WHERE (c.tenant,c.project,c.status,c.operation,a.status,c.context_digest,q.context_digest,
            v.policy_bundle_sha,v.request_fingerprint,q.request_seal_sha,q.host_seal_sha)=
            (t,p,'consumed','approve','approved',a.context_fingerprint,a.context_fingerprint,
            bundle,fp,proof->>'request_seal_sha',proof->>'host_seal_sha')
            AND label='approval/'||a.request_id AND a.context_fingerprint='sha256:'||encode(sha256(convert_to(a.context,'UTF8')),'hex');
    IF NOT FOUND THEN outcome:='unknown'; RETURN NEXT; RETURN; END IF;
    IF grant_row.revoked THEN outcome:='revoked'; RETURN NEXT; RETURN; END IF;
    IF expected IS NULL OR grant_row.binding IS DISTINCT FROM expected OR
        (grant_row.display::jsonb->'action',grant_row.lineage->>'lineage',grant_row.display::jsonb->'delegation_chain')
        IS DISTINCT FROM (raw->'action',proof->>'lineage',grant_row.lineage) THEN outcome:='mismatch'; RETURN NEXT; RETURN; END IF;
    IF EXISTS (SELECT FROM jsonb_array_elements(grant_row.lineage->'members') m,
        LATERAL (SELECT grant_row.issuer AS issuer,grant_row.subject AS subject UNION ALL
            SELECT * FROM unnest(grant_row.linked_issuers,grant_row.linked_subjects)) parties
        WHERE lower(parties.subject COLLATE pg_catalog."unicode") COLLATE "C" IN
            (lower((m->>'principal') COLLATE pg_catalog."unicode") COLLATE "C",
             lower((m->>'agent') COLLATE pg_catalog."unicode") COLLATE "C"))
        THEN outcome:='mismatch'; RETURN NEXT; RETURN; END IF;
    SELECT z.floor_s::numeric*1000000000+z.floor_ns INTO floor_ns FROM writ_ledger.time_floor z WHERE (z.tenant,z.project)=(t,p);
    IF floor_ns IS NULL OR (writ_ledger.approval_instant(grant_row.decided_at)
        <=writ_ledger.approval_instant(observed) AND writ_ledger.approval_instant(observed)<=floor_ns)
        IS DISTINCT FROM true THEN outcome:='authority'; RETURN NEXT; RETURN; END IF;
    IF grant_row.grant_expires IS NULL OR writ_ledger.approval_instant(grant_row.grant_expires)<=floor_ns THEN outcome:='expired'; RETURN NEXT; RETURN; END IF;
    outcome:='valid'; grant_expires_at:=grant_row.grant_expires; RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.record_session_approval(text,text,text,text,bigint,text,text,text,text,text,text),
    writ_ledger.session_approval_context(text,text,text,text,bigint,text,text,text),
    writ_ledger.check_session_transition_grant(text,text,text,jsonb,text,text,text,text,jsonb) FROM PUBLIC;
COMMIT;
