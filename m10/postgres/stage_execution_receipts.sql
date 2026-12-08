-- Run in one isolated conversion transaction. The caller verifies the full
-- readback of the source COPY tables and supplies independently verified
-- assignments bound to that inventory before executing this projection.
-- Refer only to the current session's source and assignment tables.
CREATE TEMP TABLE staged_execution_receipt
    (LIKE writ_ledger.execution_receipt INCLUDING GENERATED INCLUDING CONSTRAINTS INCLUDING INDEXES)
    ON COMMIT DROP;

DO $$
DECLARE
    ledger_id text;
BEGIN
    SELECT value INTO STRICT ledger_id FROM pg_temp.meta WHERE key = 'ledger_id';
    IF ledger_id IS NULL OR ledger_id !~ '^[0-9a-f]{32}$' THEN
        RAISE EXCEPTION 'invalid source ledger identity';
    END IF;
    IF EXISTS (
        SELECT FROM pg_temp.receipt_permits AS p
        WHERE NOT EXISTS (
            SELECT FROM pg_temp.receipts AS r
            WHERE r.tenant_id COLLATE "C" = p.tenant_id
              AND r.idempotency_key COLLATE "C" = p.idempotency_key
        )
    ) THEN
        RAISE EXCEPTION 'orphan source receipt permit';
    END IF;
    -- Each supplied assignment must bind exactly one source row, including
    -- the source permit (possibly absent). Extra and missing rows both fail.
    IF EXISTS (
        SELECT FROM pg_temp.receipts AS r
        LEFT JOIN pg_temp.receipt_permits AS p
          ON p.tenant_id COLLATE "C" = r.tenant_id
         AND p.idempotency_key COLLATE "C" = r.idempotency_key
        FULL JOIN pg_temp.receipt_assignment AS a
          ON a.tenant COLLATE "C" = r.tenant_id AND a.idempotency_key COLLATE "C" = r.idempotency_key
        WHERE r.tenant_id IS NULL OR r.tenant_id = '' OR a.tenant IS NULL
           OR a.source_ledger COLLATE "C" IS DISTINCT FROM ledger_id
           OR a.fingerprint COLLATE "C" IS DISTINCT FROM r.fingerprint
           OR a.source_permit IS DISTINCT FROM p.permit_number
           OR (a.target_permit IS NULL) <> (a.source_permit IS NULL)
           OR a.project IS NULL OR a.project = ''
    ) THEN
        RAISE EXCEPTION 'source receipt assignment mismatch';
    END IF;

    INSERT INTO pg_temp.staged_execution_receipt
        (tenant, project, idempotency_key, fingerprint, grant_label, status, permit)
    SELECT r.tenant_id, a.project, r.idempotency_key, r.fingerprint,
           r.grant_label, r.status, a.target_permit
    FROM pg_temp.receipts AS r
    JOIN pg_temp.receipt_assignment AS a
      ON a.tenant COLLATE "C" = r.tenant_id AND a.idempotency_key COLLATE "C" = r.idempotency_key;
END;
$$;

-- Preserve historical grant consumption with its bound receipt. This stage
-- contains no executable grant or callable grant-issuance operation.
CREATE TEMP TABLE staged_grant_use (
    source_seq bigint PRIMARY KEY,
    label text COLLATE "C" NOT NULL,
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    idempotency_key text COLLATE "C" NOT NULL,
    UNIQUE (tenant, idempotency_key),
    FOREIGN KEY (tenant, idempotency_key) REFERENCES pg_temp.staged_execution_receipt
) ON COMMIT DROP;

DO $$
BEGIN
    -- T-reserve writes one grant-use event for each grant-backed receipt.
    IF EXISTS (
        SELECT FROM (SELECT * FROM pg_temp.staged_execution_receipt WHERE grant_label IS NOT NULL) AS r
        FULL JOIN pg_temp.grant_uses AS u
          ON r.tenant = u.tenant_id AND r.idempotency_key = u.idempotency_key
        WHERE r.tenant IS NULL OR u.seq IS NULL OR r.grant_label IS DISTINCT FROM u.label
    ) OR EXISTS (
        SELECT FROM pg_temp.grants AS g
        FULL JOIN (SELECT label COLLATE "C" AS label, count(*) AS consumed
                   FROM pg_temp.grant_uses GROUP BY label COLLATE "C") AS u
          ON g.label COLLATE "C" = u.label
        WHERE g.label IS NULL OR g.uses IS DISTINCT FROM coalesce(u.consumed, 0)
           OR g.uses < 0 OR g.max_uses IS NULL OR g.uses > g.max_uses
    ) THEN
        RAISE EXCEPTION 'source grant consumption mismatch';
    END IF;

    INSERT INTO pg_temp.staged_grant_use (source_seq, label, tenant, project, idempotency_key)
    SELECT u.seq, r.grant_label, r.tenant, r.project, r.idempotency_key
    FROM pg_temp.grant_uses AS u
    JOIN pg_temp.staged_execution_receipt AS r
      ON r.tenant = u.tenant_id AND r.idempotency_key = u.idempotency_key;
END;
$$;
