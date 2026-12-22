-- Install after key_registry.sql and enterprise_lifecycle.sql. The broker may
-- replay an observed outcome. This routine cannot reserve, resume or dispatch.
BEGIN;
CREATE FUNCTION writ_ledger.read_sealed_receipt(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_id text, p_material text, p_key text, p_fingerprint text, p_grant text
) RETURNS TABLE (epoch bigint, seal_current boolean, occupied boolean, fingerprint text,
                 grant_label text, status text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    revoked boolean;
BEGIN
    SELECT proof.epoch, proof.revoked INTO STRICT epoch, revoked
    FROM writ_ledger.key_revoked(p_tenant,p_project,p_source,p_staged,p_epoch,p_id,p_material) AS proof;
    IF epoch = p_epoch THEN
        -- key_revoked holds the scope and the registry locks until this
        -- receipt transaction finishes, including in another tenant.
        seal_current := NOT revoked AND EXISTS (SELECT FROM writ_ledger.key_registry k
            WHERE k.key_id = p_id AND k.purpose = 'ingress' AND k.material_digest = p_material);
        IF seal_current THEN
            SELECT true,
                   CASE WHEN r.project = p_project AND r.fingerprint = p_fingerprint
                             AND r.grant_label IS NOT DISTINCT FROM p_grant THEN r.status END
                INTO occupied, status FROM writ_ledger.execution_receipt AS r
            WHERE r.tenant = p_tenant AND r.idempotency_key = p_key;
            occupied := FOUND;
            IF status IS NOT NULL THEN
                fingerprint := p_fingerprint;
                grant_label := p_grant;
            END IF;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION writ_ledger.read_sealed_receipt(text,text,text,text,bigint,text,text,text,text,text) FROM PUBLIC;
COMMIT;
