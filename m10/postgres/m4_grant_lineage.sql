-- Upgrade the existing D-066 single-use ledger after promotion_receipt exists.
-- Existing use rows remain bound to their original execution receipts.
BEGIN;
ALTER TABLE writ_ledger.m4_grant_use
    ADD COLUMN IF NOT EXISTS is_promotion boolean NOT NULL DEFAULT false;
ALTER TABLE writ_ledger.m4_grant_use
    DROP CONSTRAINT m4_grant_use_tenant_idempotency_key_fkey,
    ADD COLUMN execution_key text COLLATE "C" GENERATED ALWAYS AS
        (CASE WHEN NOT is_promotion THEN idempotency_key END) STORED,
    ADD COLUMN promotion_key text COLLATE "C" GENERATED ALWAYS AS
        (CASE WHEN is_promotion THEN idempotency_key END) STORED,
    ADD FOREIGN KEY (tenant,execution_key) REFERENCES writ_ledger.execution_receipt(tenant,idempotency_key),
    ADD FOREIGN KEY (tenant,promotion_key) REFERENCES writ_ledger.promotion_receipt(tenant,idempotency_key);
ALTER TABLE writ_ledger.m4_revocation DROP CONSTRAINT m4_revocation_use_state_check,
    ADD CONSTRAINT m4_revocation_use_state_check CHECK(use_state IN ('unused','reserved','after_dispatch','promoted'));

-- Recovery may return a protected receipt only with its exact committed
-- spend. A later authorized withdrawal does not erase the historical use.
CREATE OR REPLACE FUNCTION writ_ledger.promotion_spend_intact(receipt writ_ledger.promotion_receipt)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT CASE WHEN receipt.audit->'grant_sha256'='null'::jsonb THEN NOT EXISTS (
        SELECT FROM writ_ledger.m4_grant_use u WHERE (u.tenant,u.project,u.promotion_key)=
            (receipt.tenant,receipt.project,receipt.idempotency_key))
    ELSE EXISTS (
        SELECT FROM writ_ledger.m4_grant_use u WHERE (u.tenant,u.project,u.promotion_key)=
            (receipt.tenant,receipt.project,receipt.idempotency_key)
            AND receipt.audit->>'grant_sha256'='sha256:'||encode(sha256(convert_to(u.grant_label,'UTF8')),'hex'))
    END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.promotion_spend_intact(writ_ledger.promotion_receipt) FROM PUBLIC;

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

COMMIT;
