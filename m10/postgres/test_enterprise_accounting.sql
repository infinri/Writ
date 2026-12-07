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
    UPDATE writ_ledger.execution_receipt SET status = 'unknown_reconcile', permit = 1
    WHERE tenant = 'quota-test' AND idempotency_key = 'one';
    IF (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 1 THEN
        RAISE EXCEPTION 'unresolved receipt released its quota';
    END IF;
    UPDATE writ_ledger.execution_receipt SET status = 'observed_success'
    WHERE tenant = 'quota-test' AND idempotency_key = 'one';
    IF (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant = 'quota-test') <> 0 THEN
        RAISE EXCEPTION 'confirmed receipt did not release its quota';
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
