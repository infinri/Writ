-- Upgrade in place so previously granted reconciliation privileges and explicit
-- revocations keep their original grantors. Both directions of a mixed-version
-- deployment reject the new header/array length before changing any receipts.
BEGIN;
CREATE OR REPLACE FUNCTION writ_ledger.reconcile_execution(
    p_tenant text, p_project text, p_source text, p_staged text, p_epoch bigint,
    p_keys text[], p_fingerprints text[], p_permits bigint[], p_outcomes text[]
)
RETURNS TABLE (epoch bigint, successes bigint, failures bigint, unknowns bigint)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    requested integer := cardinality(p_keys);
    expected_changes bigint;
    matched bigint;
    pending_count bigint;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'reconciliation requires current committed state' USING ERRCODE = 'W0001';
    END IF;
    epoch := writ_ledger.current_epoch(p_tenant, p_project, p_source, p_staged, true);
    IF epoch IS NULL OR epoch IS DISTINCT FROM p_epoch THEN
        RETURN NEXT;
        RETURN;
    END IF;
    -- Encode the version even for a genuinely empty scan. Older clients sent
    -- only evidenced receipts and could silently sweep another worker's dispatch.
    IF requested IS NULL OR cardinality(p_fingerprints) IS DISTINCT FROM requested
       OR cardinality(p_permits) IS DISTINCT FROM requested
       OR cardinality(p_outcomes) IS DISTINCT FROM requested + 1
       OR array_ndims(p_outcomes) IS DISTINCT FROM 1
       OR p_outcomes[1] IS DISTINCT FROM 'writ-reconciliation/2' THEN
        RAISE EXCEPTION 'invalid reconciliation snapshot' USING ERRCODE = 'W0001';
    END IF;
    PERFORM 1 FROM writ_ledger.tenant_quota WHERE tenant = p_tenant FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'execution quota is missing';
    END IF;
    SELECT count(*) INTO pending_count FROM writ_ledger.execution_receipt
      WHERE tenant = p_tenant AND project = p_project AND status IN ('dispatched','unknown_reconcile');

    -- Lock order is scope then tenant. Every receipt mutation takes these same
    -- locks. Until commit, both the current pending set and the matches are stable.
    SELECT count(DISTINCT receipt.idempotency_key),
           count(*) FILTER (WHERE receipt.status <> split_part(scan.transition,'/',2))
      INTO matched, expected_changes
      FROM unnest(p_keys,p_fingerprints,p_permits,p_outcomes[2:]) AS scan(key,fingerprint,permit,transition)
      JOIN writ_ledger.execution_receipt AS receipt ON receipt.tenant = p_tenant
       AND receipt.project = p_project AND receipt.idempotency_key = scan.key
       AND receipt.fingerprint = scan.fingerprint AND receipt.permit IS NOT DISTINCT FROM scan.permit
       AND receipt.status IN ('dispatched','unknown_reconcile')
       AND (scan.transition = receipt.status || '/unknown_reconcile'
            OR (receipt.permit IS NOT NULL AND scan.transition IN
                (receipt.status || '/observed_success', receipt.status || '/observed_failure')));
    IF requested <> pending_count OR matched <> requested THEN
        RAISE EXCEPTION 'reconciliation snapshot changed or incomplete' USING ERRCODE = 'W0001';
    END IF;

    WITH changed AS (
        UPDATE writ_ledger.execution_receipt AS receipt SET status = split_part(scan.transition,'/',2)
        FROM unnest(p_keys,p_outcomes[2:]) AS scan(key,transition)
        WHERE receipt.tenant = p_tenant AND receipt.project = p_project AND receipt.idempotency_key = scan.key
          AND receipt.status <> split_part(scan.transition,'/',2)
        RETURNING receipt.tenant, receipt.idempotency_key, receipt.status, receipt.permit
    ), recorded AS (
        INSERT INTO writ_ledger.reconciliation_event (tenant,idempotency_key,epoch,status,permit,evidence)
        SELECT tenant,idempotency_key,p_epoch,status,permit,
               CASE WHEN status = 'unknown_reconcile' THEN 'none' ELSE 'adapter_record' END FROM changed
        RETURNING status
    )
    SELECT count(*) FILTER (WHERE status = 'observed_success'),
           count(*) FILTER (WHERE status = 'observed_failure'),
           count(*) FILTER (WHERE status = 'unknown_reconcile')
      INTO successes, failures, unknowns FROM recorded;
    IF successes + failures + unknowns <> expected_changes THEN
        RAISE EXCEPTION 'reconciliation changes did not persist';
    END IF;
    RETURN NEXT;
END;
$$;
COMMIT;
