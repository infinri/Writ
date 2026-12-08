-- Temporary evidence for one disjoint append to an independently pinned target.
CREATE TEMP TABLE staged_tenant_charge ON COMMIT DROP AS
WITH source AS (
    SELECT tenant_id COLLATE "C" AS tenant, count(*) FILTER (
        WHERE status IN ('reserved','dispatched','unknown_reconcile')) AS source_charge
    FROM pg_temp.receipts GROUP BY tenant_id COLLATE "C"
), projected AS (
    SELECT tenant, count(*) FILTER (WHERE outstanding_charge) AS projected_charge
    FROM pg_temp.staged_execution_receipt GROUP BY tenant
)
SELECT tenant, quota_limit, prior_outstanding, coalesce(source_charge,0) AS source_charge,
       coalesce(projected_charge,0) AS projected_charge, expected_outstanding
FROM pg_temp.quota_input FULL JOIN source USING (tenant) FULL JOIN projected USING (tenant);

CREATE TEMP TABLE staged_permit_allocator ON COMMIT DROP AS
SELECT c.value AS source_last_issued, a.prior_next_permit, a.expected_next_permit
FROM pg_temp.counters c CROSS JOIN pg_temp.allocator_input a WHERE c.name='next_permit';

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_temp.staged_tenant_charge
               WHERE quota_limit IS NULL OR quota_limit<=0 OR prior_outstanding<0
                  OR source_charge<>projected_charge OR expected_outstanding>quota_limit
                  OR prior_outstanding::numeric+source_charge<>expected_outstanding) THEN
        RAISE EXCEPTION 'tenant enrollment or charge reconciliation differs';
    END IF;
    IF (SELECT count(*) FROM pg_temp.staged_permit_allocator)<>1 OR EXISTS (
        SELECT FROM pg_temp.staged_permit_allocator WHERE source_last_issued IS NULL
            OR source_last_issued<0 OR prior_next_permit<1
            OR expected_next_permit<>prior_next_permit::numeric+source_last_issued
    ) THEN RAISE EXCEPTION 'allocator commitments differ'; END IF;
    -- Both orders must tile their prefixes exactly, including allocations with
    -- no retained receipt. Numeric arithmetic cannot wrap at the bigint limit.
    IF EXISTS (
        WITH spans AS (
            SELECT *, target_first::numeric+source_last-source_first AS target_last
            FROM pg_temp.staged_permit_range
        ), ordered AS (
            SELECT *, lag(source_last) OVER (ORDER BY source_first) AS prev_source,
                      lag(target_last) OVER (ORDER BY target_first) AS prev_target FROM spans
        )
        SELECT FROM ordered CROSS JOIN pg_temp.staged_permit_allocator
        WHERE source_first<>coalesce(prev_source::numeric+1,1) OR source_last<source_first
           OR target_first<>coalesce(prev_target+1,prior_next_permit)
           OR source_last>source_last_issued OR target_last>=expected_next_permit
    ) OR (SELECT coalesce(max(source_last),0) FROM pg_temp.staged_permit_range)
          <> (SELECT source_last_issued FROM pg_temp.staged_permit_allocator) THEN
        RAISE EXCEPTION 'permit ranges differ from allocated prefixes';
    END IF;
    IF EXISTS (
        SELECT FROM pg_temp.receipt_assignment a LEFT JOIN pg_temp.staged_permit_range r
          ON a.source_permit BETWEEN r.source_first AND r.source_last
        WHERE a.source_permit IS NOT NULL AND
              a.target_permit IS DISTINCT FROM r.target_first::numeric+a.source_permit-r.source_first
    ) THEN RAISE EXCEPTION 'receipt assignment differs from allocator ranges'; END IF;
END $$;
