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

-- Retain source sequence numbers. The SQLite history predates the target
-- writer epochs, so this projection never assigns an inferred epoch.
CREATE TEMP TABLE staged_reconciliation (
    source_seq bigint PRIMARY KEY,
    receipt_event_seq bigint NOT NULL UNIQUE,
    tenant text COLLATE "C" NOT NULL,
    project text COLLATE "C" NOT NULL,
    idempotency_key text COLLATE "C" NOT NULL,
    status text NOT NULL CHECK (status IN ('unknown_reconcile','observed_success','observed_failure')),
    evidence text NOT NULL CHECK (evidence IN ('adapter_record','none')),
    source_permit bigint,
    target_permit bigint,
    CHECK ((status = 'unknown_reconcile') = (evidence = 'none')),
    CHECK (evidence <> 'adapter_record' OR target_permit IS NOT NULL),
    UNIQUE (tenant, idempotency_key, status),
    FOREIGN KEY (tenant, idempotency_key) REFERENCES pg_temp.staged_execution_receipt
) ON COMMIT DROP;

DO $$
BEGIN
    INSERT INTO pg_temp.staged_reconciliation
    SELECT h.seq, e.seq, a.tenant, a.project, a.idempotency_key, h.outcome, h.evidence,
           h.permit_number, a.target_permit
    FROM pg_temp.reconciliations AS h
    LEFT JOIN pg_temp.receipt_assignment AS a
      ON a.tenant COLLATE "C" = h.tenant_id AND a.idempotency_key COLLATE "C" = h.idempotency_key
         AND a.source_permit IS NOT DISTINCT FROM h.permit_number
    LEFT JOIN pg_temp.receipt_events AS e
      ON e.tenant_id COLLATE "C" = h.tenant_id AND e.idempotency_key COLLATE "C" = h.idempotency_key
         AND e.status COLLATE "C" = h.outcome AND e.cause = 'reconcile';

    -- Reconciliation can progress from unknown to observed. A terminal
    -- result cannot be followed by another reconciliation or be redispatched.
    IF EXISTS (
        SELECT FROM (
            SELECT h.*, lead(source_seq) OVER history AS following,
                   lag(receipt_event_seq) OVER history AS prior_event
            FROM pg_temp.staged_reconciliation AS h
            WINDOW history AS (PARTITION BY tenant, idempotency_key ORDER BY source_seq)
        ) AS h JOIN pg_temp.staged_execution_receipt AS r USING (tenant, idempotency_key)
        WHERE (h.following IS NULL AND h.status IS DISTINCT FROM r.status)
           OR (h.following IS NOT NULL AND h.status <> 'unknown_reconcile')
           OR h.prior_event >= h.receipt_event_seq
    ) THEN
        RAISE EXCEPTION 'inconsistent source reconciliation history';
    END IF;
END;
$$;

-- The append-only receipt journal spans revisions that predate the separate
-- reconciliation detail table. Verify that journal directly, retaining valid
-- legacy outcomes with no manufactured permit, epoch or adapter evidence.
DO $$
BEGIN
    IF EXISTS (
        WITH history AS (
            SELECT e.*,
                lag(status) OVER stream AS prior_status,
                lead(seq) OVER stream AS following
            FROM pg_temp.receipt_events AS e
            WINDOW stream AS (PARTITION BY tenant_id COLLATE "C", idempotency_key COLLATE "C" ORDER BY seq)
        )
        SELECT FROM history AS h
        FULL JOIN pg_temp.staged_execution_receipt AS r
          ON r.tenant = h.tenant_id AND r.idempotency_key = h.idempotency_key
        WHERE h.seq IS NULL OR r.tenant IS NULL
           OR (h.following IS NULL AND h.status IS DISTINCT FROM r.status)
           OR (CASE h.cause
               WHEN 'reserve' THEN h.prior_status IS NULL AND h.status = 'reserved'
               WHEN 'dispatch' THEN h.prior_status = 'reserved' AND h.status = 'dispatched'
               WHEN 'observe' THEN h.prior_status = 'dispatched'
                    AND h.status IN ('observed_success','observed_failure')
               WHEN 'reconcile' THEN (h.prior_status = 'dispatched' AND h.status = 'unknown_reconcile')
                    OR (h.prior_status IN ('dispatched','unknown_reconcile')
                        AND h.status IN ('observed_success','observed_failure'))
               ELSE false
               END) IS DISTINCT FROM true
    ) THEN
        RAISE EXCEPTION 'inconsistent source receipt event history';
    END IF;
END;
$$;

CREATE TEMP TABLE staged_receipt_event ON COMMIT DROP AS
SELECT e.seq AS source_seq, r.tenant, r.project, r.idempotency_key, e.status, e.cause
FROM pg_temp.receipt_events AS e
JOIN pg_temp.staged_execution_receipt AS r
  ON r.tenant = e.tenant_id AND r.idempotency_key = e.idempotency_key;
