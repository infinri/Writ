BEGIN;
INSERT INTO writ_migration.writer_admission (tenant, project, source_digest, staged_digest, epoch)
VALUES ('quota-test', 'first', repeat('a', 64), repeat('b', 64), 1),
       ('quota-test', 'second', repeat('a', 64), repeat('b', 64), 1);
INSERT INTO writ_ledger.tenant_quota VALUES ('quota-test', 1, 0);
INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status)
VALUES ('quota-test', 'first', 'one', 'sha256:' || repeat('b', 64), 'reserved');

DO $$
BEGIN
    IF (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 1 THEN
        RAISE EXCEPTION 'reserved receipt did not charge one unit';
    END IF;
    INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status)
    VALUES ('quota-test', 'first', 'one', 'sha256:' || repeat('b', 64), 'reserved') ON CONFLICT DO NOTHING;
    BEGIN
        INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status)
        VALUES ('quota-test', 'second', 'two', 'sha256:' || repeat('c', 64), 'reserved');
        RAISE EXCEPTION 'tenant quota allowed a second outstanding receipt';
    EXCEPTION WHEN check_violation THEN
        IF EXISTS (SELECT 1 FROM writ_ledger.execution_receipt
                   WHERE tenant = 'quota-test' AND idempotency_key = 'two') THEN
            RAISE EXCEPTION 'failed quota charge left a receipt behind';
        END IF;
    END;
    BEGIN
        UPDATE writ_ledger.execution_receipt SET status = 'dispatched'
        WHERE tenant = 'quota-test' AND idempotency_key = 'one';
        RAISE EXCEPTION 'dispatch without a permit was allowed';
    EXCEPTION WHEN check_violation THEN
        NULL;
    END;
    BEGIN
        UPDATE writ_ledger.execution_receipt SET status = 'observed_success'
        WHERE tenant = 'quota-test' AND idempotency_key = 'one';
        RAISE EXCEPTION 'reservation was allowed to skip dispatch';
    EXCEPTION WHEN check_violation THEN
        NULL;
    END;
    UPDATE writ_ledger.execution_receipt SET status = 'dispatched', permit = 1
    WHERE tenant = 'quota-test' AND idempotency_key = 'one';
    BEGIN
        UPDATE writ_ledger.execution_receipt SET permit = 2
        WHERE tenant = 'quota-test' AND idempotency_key = 'one';
        RAISE EXCEPTION 'dispatch permit was changed';
    EXCEPTION WHEN check_violation THEN
        NULL;
    END;
    UPDATE writ_ledger.execution_receipt SET status = 'unknown_reconcile'
    WHERE tenant = 'quota-test' AND idempotency_key = 'one';
    IF (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 1 THEN
        RAISE EXCEPTION 'unresolved receipt released its quota';
    END IF;
    UPDATE writ_ledger.execution_receipt SET status = 'observed_success'
    WHERE tenant = 'quota-test' AND idempotency_key = 'one';
    IF (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 0 THEN
        RAISE EXCEPTION 'confirmed receipt did not release its quota';
    END IF;
    BEGIN
        UPDATE writ_ledger.execution_receipt SET status = 'observed_failure'
        WHERE tenant = 'quota-test' AND idempotency_key = 'one';
        RAISE EXCEPTION 'terminal receipt was changed';
    EXCEPTION WHEN check_violation THEN
        NULL;
    END;
    IF NOT EXISTS (
        SELECT FROM writ_ledger.execution_receipt
        WHERE tenant = 'quota-test' AND idempotency_key = 'one'
          AND status = 'observed_success' AND permit = 1
    ) THEN
        RAISE EXCEPTION 'observed receipt lost status or dispatch permit';
    END IF;

    -- Conversion may stage proven legacy outcomes without a recorded permit.
    INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status)
    VALUES ('quota-test', 'first', 'legacy-outcome', 'sha256:' || repeat('d', 64), 'observed_success'),
           ('quota-test', 'second', 'legacy-unknown', 'sha256:' || repeat('e', 64), 'unknown_reconcile');
    UPDATE writ_ledger.execution_receipt SET status = 'observed_failure'
    WHERE tenant = 'quota-test' AND idempotency_key = 'legacy-unknown';
    IF NOT EXISTS (
        SELECT FROM writ_ledger.execution_receipt
        WHERE tenant = 'quota-test' AND idempotency_key = 'legacy-unknown'
          AND status = 'observed_failure' AND permit IS NULL
    ) THEN
        RAISE EXCEPTION 'legacy resolution did not preserve the absent permit';
    END IF;
END;
$$;

UPDATE writ_migration.writer_admission SET admitted_epoch = epoch WHERE tenant = 'quota-test';
INSERT INTO writ_ledger.scope_role VALUES ('quota-test', 'first', session_user::regrole);
INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status, permit)
VALUES ('quota-test', 'first', 'pending', 'sha256:' || repeat('f', 64), 'dispatched', 5);

DO $$
DECLARE
    fingerprint text := 'sha256:' || repeat('f', 64);
    result record;
BEGIN
    FOR result IN
        SELECT attempt.*, observed.epoch, observed.observed
        FROM (VALUES
            ('second', 1, fingerprint, 5, 'observed_success', NULL::bigint),
            ('first', 2, fingerprint, 5, 'observed_success', 1),
            ('first', 1, 'sha256:' || repeat('a', 64), 5, 'observed_success', 1),
            ('first', 1, fingerprint, 5, 'reserved', 1),
            ('first', 1, fingerprint, 4, 'observed_success', 1),
            ('first', 1, fingerprint, NULL, 'observed_failure', 1)
        ) AS attempt(project, requested_epoch, digest, permit, status, expected_epoch)
        CROSS JOIN LATERAL writ_ledger.observe_execution(
            'quota-test', project, repeat('a', 64), repeat('b', 64),
            requested_epoch, 'pending', digest, 'writ-observation/1/' || status || '/' || permit::text) AS observed
    LOOP
        IF result.observed IS DISTINCT FROM false OR result.epoch IS DISTINCT FROM result.expected_epoch THEN
            RAISE EXCEPTION 'observation ignored a required binding';
        END IF;
    END LOOP;
    IF EXISTS (SELECT FROM writ_ledger.observation_event WHERE tenant = 'quota-test') THEN
        RAISE EXCEPTION 'refused observation appended an event';
    END IF;

    -- Force failure after receipt and tenant-charge mutation.
    INSERT INTO writ_ledger.observation_event VALUES ('quota-test', 'pending', 1, 'observed_failure', 5);
    BEGIN
        PERFORM writ_ledger.observe_execution('quota-test', 'first', repeat('a', 64), repeat('b', 64),
                                             1, 'pending', fingerprint, 'writ-observation/1/observed_success/5');
        RAISE EXCEPTION 'expected duplicate observation event to abort';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    IF NOT EXISTS (SELECT FROM writ_ledger.execution_receipt WHERE tenant = 'quota-test'
                   AND idempotency_key = 'pending' AND status = 'dispatched' AND permit = 5)
       OR (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 1 THEN
        RAISE EXCEPTION 'failed event did not roll back receipt and charge';
    END IF;
    DELETE FROM writ_ledger.observation_event WHERE tenant = 'quota-test';
    SELECT * INTO STRICT result FROM writ_ledger.observe_execution(
        'quota-test', 'first', repeat('a', 64), repeat('b', 64), 1, 'pending', fingerprint, 'writ-observation/1/observed_success/5');
    IF result.observed IS DISTINCT FROM true OR result.epoch IS DISTINCT FROM 1
       OR NOT EXISTS (SELECT FROM writ_ledger.observation_event WHERE tenant = 'quota-test'
                      AND idempotency_key = 'pending' AND status = 'observed_success' AND permit = 5 AND epoch = 1)
       OR (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 0 THEN
        RAISE EXCEPTION 'successful observation did not persist its bound event and charge release';
    END IF;
    SELECT * INTO STRICT result FROM writ_ledger.observe_execution(
        'quota-test', 'first', repeat('a', 64), repeat('b', 64), 1, 'pending', fingerprint, 'writ-observation/1/observed_failure/5');
    IF result.observed IS DISTINCT FROM false THEN
        RAISE EXCEPTION 'second observation overwrote existing outcome';
    END IF;
END;
$$;

-- Two independent scopes of the same tenant. One bound worker can only
-- scan and reconcile its admitted project, regardless of tenant-wide quota.
UPDATE writ_ledger.tenant_quota SET quota_limit = 8 WHERE tenant = 'quota-test';
INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status, permit)
SELECT 'quota-test', project, key, 'sha256:' || repeat('a', 64), status, permit
FROM (VALUES ('first','resolve','dispatched',21), ('first','recover','unknown_reconcile',22),
             ('first','uncertain','dispatched',23), ('first','legacy','unknown_reconcile',NULL),
             ('second','private','dispatched',24)) AS seeds(project,key,status,permit);

DO $$
DECLARE
    source text := repeat('a',64);
    staged text := repeat('b',64);
    fingerprint text := 'sha256:' || repeat('a',64);
    scanned text[];
    result record;
BEGIN
    SELECT array_agg(idempotency_key ORDER BY idempotency_key) INTO scanned
    FROM writ_ledger.read_pending_execution('quota-test','first',source,staged,1);
    IF scanned IS DISTINCT FROM ARRAY['legacy','recover','resolve','uncertain'] THEN
        RAISE EXCEPTION 'reconciliation scan returned incorrect scope or status';
    END IF;
    IF EXISTS (SELECT FROM writ_ledger.read_pending_execution('quota-test','second',source,staged,1))
       OR EXISTS (SELECT FROM writ_ledger.read_pending_execution('quota-test','first',staged,source,1))
       OR EXISTS (SELECT FROM writ_ledger.read_pending_execution('quota-test','first',source,staged,2)
                  WHERE epoch <> 1 OR idempotency_key IS NOT NULL OR status IS NOT NULL OR permit IS NOT NULL) THEN
        RAISE EXCEPTION 'reconciliation scan crossed authorization or fence';
    END IF;

    -- All invalid batches contain one correct proof and one incorrect proof.
    -- A rejected proof must roll back the whole statement and quota release.
    FOR result IN SELECT * FROM (VALUES ('private',24,fingerprint), ('recover',99,fingerprint),
                                  ('recover',22,'different'), ('legacy',22,fingerprint),
                                  ('resolve',21,fingerprint)) AS rejected(key,permit,digest)
    LOOP
        BEGIN
            PERFORM writ_ledger.reconcile_execution('quota-test','first',source,staged,1,
                ARRAY['resolve',result.key,'uncertain','legacy'],ARRAY[fingerprint,result.digest,fingerprint,fingerprint],
                ARRAY[21,result.permit,23,NULL]::bigint[],ARRAY['writ-reconciliation/2','dispatched/observed_success',
                'unknown_reconcile/observed_failure','dispatched/unknown_reconcile','unknown_reconcile/unknown_reconcile']);
            RAISE EXCEPTION 'mismatched or repeated reconciliation proof allowed';
        EXCEPTION WHEN SQLSTATE 'W0001' THEN NULL;
        END;
        IF (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 5
           OR EXISTS (SELECT FROM writ_ledger.reconciliation_event WHERE tenant = 'quota-test') THEN
            RAISE EXCEPTION 'partial batch survived failed evidence binding';
        END IF;
    END LOOP;
    SELECT * INTO STRICT result FROM writ_ledger.reconcile_execution('quota-test','first',source,staged,2,
        ARRAY[]::text[], ARRAY[]::text[], ARRAY[]::bigint[], ARRAY[]::text[]);
    IF result.epoch IS DISTINCT FROM 1 OR result.unknowns IS NOT NULL THEN
        RAISE EXCEPTION 'stale fence reconciled';
    END IF;
    SELECT * INTO STRICT result FROM writ_ledger.reconcile_execution('quota-test','second',source,staged,1,
        ARRAY[]::text[], ARRAY[]::text[], ARRAY[]::bigint[], ARRAY[]::text[]);
    IF result.epoch IS NOT NULL OR result.unknowns IS NOT NULL THEN
        RAISE EXCEPTION 'unauthorized project reconciled';
    END IF;
    SELECT * INTO STRICT result FROM writ_ledger.reconcile_execution('quota-test','first',source,staged,1,
        ARRAY['resolve','recover','uncertain','legacy'], array_fill(fingerprint,ARRAY[4]), ARRAY[21,22,23,NULL]::bigint[],
        ARRAY['writ-reconciliation/2','dispatched/observed_success','unknown_reconcile/observed_failure',
              'dispatched/unknown_reconcile','unknown_reconcile/unknown_reconcile']);
    IF ROW(result.epoch,result.successes,result.failures,result.unknowns) IS DISTINCT FROM ROW(1::bigint,1::bigint,1::bigint,1::bigint)
       OR (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 3
       OR NOT EXISTS (SELECT FROM writ_ledger.execution_receipt WHERE tenant = 'quota-test'
                      AND idempotency_key = 'private' AND status = 'dispatched')
       OR NOT EXISTS (SELECT FROM writ_ledger.execution_receipt WHERE tenant = 'quota-test'
                      AND idempotency_key = 'legacy' AND status = 'unknown_reconcile' AND permit IS NULL)
       OR NOT EXISTS (SELECT FROM writ_ledger.reconciliation_event WHERE tenant = 'quota-test'
                      AND idempotency_key = 'uncertain' AND status = 'unknown_reconcile' AND permit = 23 AND evidence = 'none')
       OR (SELECT count(*) FROM writ_ledger.reconciliation_event WHERE tenant = 'quota-test'
           AND evidence = 'adapter_record' AND permit IN (21,22)) <> 2 THEN
        RAISE EXCEPTION 'scope, evidence, quota or outcomes changed incorrectly';
    END IF;
    SELECT * INTO STRICT result FROM writ_ledger.reconcile_execution('quota-test','first',source,staged,1,
        ARRAY['uncertain','legacy'], ARRAY[fingerprint,fingerprint], ARRAY[23,NULL]::bigint[],
        ARRAY['writ-reconciliation/2','unknown_reconcile/unknown_reconcile','unknown_reconcile/unknown_reconcile']);
    IF result.unknowns IS DISTINCT FROM 0 OR result.successes IS DISTINCT FROM 0 OR result.failures IS DISTINCT FROM 0 THEN
        RAISE EXCEPTION 'repeat uncertainty scan reapplied a result';
    END IF;
END;
$$;
ROLLBACK;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test')
       OR EXISTS (SELECT 1 FROM writ_ledger.execution_receipt WHERE tenant = 'quota-test') THEN
        RAISE EXCEPTION 'rolled-back quota test inventory persisted';
    END IF;
END;
$$;
