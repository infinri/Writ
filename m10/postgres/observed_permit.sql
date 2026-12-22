-- Upgrade the observer entry point without rewriting carried evidence.
-- Keep the existing function OID and its complete grant/revocation chain.
-- The last argument now carries an exact versioned status and original permit.
-- Comparing the canonical token to the stored number avoids accepting legacy
-- bare statuses, lossy casts, ambiguous numbers or unknown versions.
BEGIN;
CREATE OR REPLACE FUNCTION writ_ledger.observe_execution(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_key text, p_fingerprint text, p_status text
)
RETURNS TABLE (epoch bigint, observed boolean)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    dispatched_permit bigint;
    terminal text := split_part(p_status, '/', 3);
BEGIN
    epoch := writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, true);
    observed := false;
    IF epoch = p_epoch AND terminal IN ('observed_success', 'observed_failure') THEN
        -- Serialize tenant accounting before taking the receipt lock.
        PERFORM 1 FROM writ_ledger.tenant_quota WHERE tenant = p_tenant FOR UPDATE;
        UPDATE writ_ledger.execution_receipt AS receipt SET status = terminal
        WHERE receipt.tenant = p_tenant AND receipt.project = p_project
          AND receipt.idempotency_key = p_key AND receipt.fingerprint = p_fingerprint
          AND receipt.status = 'dispatched'
          AND p_status = 'writ-observation/1/' || terminal || '/' || receipt.permit::text
        RETURNING receipt.permit INTO dispatched_permit;
        IF FOUND THEN
            INSERT INTO writ_ledger.observation_event (tenant, idempotency_key, epoch, status, permit)
            VALUES (p_tenant, p_key, p_epoch, terminal, dispatched_permit);
            IF NOT FOUND THEN
                RAISE EXCEPTION 'observation event did not persist';
            END IF;
            observed := true;
        END IF;
    END IF;
    RETURN NEXT;
END;
$$;
COMMIT;
