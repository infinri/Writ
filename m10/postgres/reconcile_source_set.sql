-- Read the target baseline in the same repeatable snapshot used for comparison.
-- Every new table is temporary. The caller rolls the transaction back.
CREATE TEMP TABLE receipts (
    ord integer NOT NULL, tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL,
    key text COLLATE "C" NOT NULL, fp text NOT NULL CHECK (fp ~ '^sha256:[0-9a-f]{64}$'),
    state text NOT NULL CHECK (state IN ('reserved','dispatched','unknown_reconcile','observed_success','observed_failure')),
    permit bigint UNIQUE CHECK (permit>0), charge boolean NOT NULL, PRIMARY KEY(tenant,key),
    CHECK (charge=(state IN ('reserved','dispatched','unknown_reconcile'))),
    CHECK ((state<>'reserved' OR permit IS NULL) AND (state<>'dispatched' OR permit IS NOT NULL)),
    CHECK (tenant NOT IN ('','*') AND project NOT IN ('','*') AND key<>'')
) ON COMMIT DROP;
INSERT INTO pg_temp.receipts SELECT ord, entry->>'tenant',entry->>'project',entry->>'idempotency_key',entry->>'fingerprint',
    entry->>'status',(entry->>'permit')::bigint,(entry->>'outstanding_charge')::boolean
    FROM pg_temp.records WHERE name='staged_execution_receipt';

CREATE TEMP TABLE alloc (
    ord integer PRIMARY KEY, last_issued bigint NOT NULL CHECK(last_issued>=0),
    prior bigint NOT NULL CHECK(prior>0), following bigint NOT NULL CHECK(following=prior::numeric+last_issued)
) ON COMMIT DROP;
INSERT INTO pg_temp.alloc SELECT ord,(entry->>'source_last_issued')::bigint,
    (entry->>'prior_next_permit')::bigint,(entry->>'expected_next_permit')::bigint
    FROM pg_temp.records WHERE name='staged_permit_allocator';

CREATE TEMP TABLE ranges (
    ord integer REFERENCES pg_temp.alloc, lo bigint NOT NULL CHECK(lo>0), hi bigint NOT NULL CHECK(hi>=lo),
    dest bigint NOT NULL CHECK(dest>0), PRIMARY KEY(ord,lo), UNIQUE(ord,dest)
) ON COMMIT DROP;
INSERT INTO pg_temp.ranges SELECT ord,(entry->>'source_first')::bigint,(entry->>'source_last')::bigint,
    (entry->>'target_first')::bigint FROM pg_temp.records WHERE name='staged_permit_range';

CREATE TEMP TABLE charges (
    ord integer, tenant text COLLATE "C", quota bigint NOT NULL CHECK(quota>0), prior bigint NOT NULL CHECK(prior>=0),
    source_charge bigint NOT NULL CHECK(source_charge>=0), projected bigint NOT NULL CHECK(projected=source_charge),
    following bigint NOT NULL CHECK(following=prior::numeric+projected AND following<=quota), PRIMARY KEY(ord,tenant)
) ON COMMIT DROP;
INSERT INTO pg_temp.charges SELECT ord,entry->>'tenant',(entry->>'quota_limit')::bigint,
    (entry->>'prior_outstanding')::bigint,(entry->>'source_charge')::bigint,(entry->>'projected_charge')::bigint,
    (entry->>'expected_outstanding')::bigint FROM pg_temp.records WHERE name='staged_tenant_charge';

CREATE TEMP TABLE outcomes (
    ord integer, ledger text NOT NULL, original bigint CHECK(original>0), permit bigint UNIQUE NOT NULL,
    tenant text COLLATE "C" NOT NULL, project text COLLATE "C" NOT NULL, key text COLLATE "C" NOT NULL,
    fp text NOT NULL, result text NOT NULL CHECK(result IN ('applied','failed')), effect_seq bigint CHECK(effect_seq>0),
    PRIMARY KEY(ord,original), UNIQUE(ord,effect_seq), CHECK((result='applied')=(effect_seq IS NOT NULL))
) ON COMMIT DROP;
INSERT INTO pg_temp.outcomes SELECT ord,entry->>'source_ledger',(entry->>'source_permit')::bigint,
    (entry->>'target_permit')::bigint,entry->>'tenant',entry->>'project',entry->>'idempotency_key',entry->>'fingerprint',
    entry->>'result',(entry->>'source_effect_seq')::bigint FROM pg_temp.records WHERE name='staged_controlled_effect';

DO $$
BEGIN
    IF (SELECT count(*) FROM writ_ledger.permit_allocator WHERE singleton)<>1 OR
       (SELECT count(*) FROM pg_temp.alloc)<>(SELECT count(*) FROM pg_temp.source_set)
       OR EXISTS (SELECT FROM writ_ledger.execution_receipt r,writ_ledger.permit_allocator a WHERE r.permit>=a.next_permit)
       OR EXISTS (SELECT FROM (SELECT prior,lag(following) OVER(ORDER BY ord) AS prev FROM pg_temp.alloc) a
           WHERE a.prior<>coalesce(prev,(SELECT next_permit FROM writ_ledger.permit_allocator WHERE singleton)))
       OR EXISTS (SELECT FROM pg_temp.alloc a WHERE last_issued<>(SELECT coalesce(max(hi),0) FROM pg_temp.ranges r WHERE r.ord=a.ord))
       OR EXISTS (SELECT FROM (SELECT r.*,lag(hi::numeric+1) OVER(PARTITION BY ord ORDER BY lo) AS next_src,
               lag(dest::numeric+hi-lo+1) OVER(PARTITION BY ord ORDER BY dest) AS next_dest FROM pg_temp.ranges r) r
           JOIN pg_temp.alloc a USING(ord) WHERE lo<>coalesce(next_src,1) OR dest<>coalesce(next_dest,a.prior)
               OR dest::numeric+hi-lo>=a.following)
       OR EXISTS (SELECT FROM pg_temp.receipts r JOIN pg_temp.alloc a USING(ord)
           WHERE r.permit IS NOT NULL AND (r.permit<a.prior OR r.permit>=a.following)) THEN
        RAISE EXCEPTION 'allocator or issued ranges differ';
    END IF;

    IF EXISTS (SELECT FROM pg_temp.receipts r JOIN writ_ledger.execution_receipt t
           ON (t.tenant,t.idempotency_key)=(r.tenant,r.key))
       OR EXISTS (SELECT FROM pg_temp.receipts r JOIN writ_ledger.promotion_receipt t
           ON (t.tenant,t.idempotency_key)=(r.tenant,r.key))
       OR EXISTS (SELECT FROM pg_temp.receipts r JOIN writ_ledger.m4_grant_use t
           ON (t.tenant,t.idempotency_key)=(r.tenant,r.key))
       OR EXISTS (SELECT FROM pg_temp.records WHERE name='staged_grant_use'
           GROUP BY entry->>'tenant',entry->>'project',entry->>'label' HAVING count(*)>1)
       OR EXISTS (SELECT FROM pg_temp.records g JOIN writ_ledger.m4_grant_use t ON
           (t.tenant,t.project,t.grant_label)=(g.entry->>'tenant',g.entry->>'project',g.entry->>'label')
           WHERE g.name='staged_grant_use')
       OR EXISTS (SELECT FROM pg_temp.receipts r LEFT JOIN writ_migration.writer_admission a USING(tenant,project)
           WHERE a.tenant IS NULL OR a.admitted_epoch IS NOT NULL) THEN
        RAISE EXCEPTION 'target receipt identity or admission conflict';
    END IF;

    IF EXISTS (SELECT FROM (SELECT c.*,lag(following) OVER(PARTITION BY tenant ORDER BY ord) AS prev FROM pg_temp.charges c) c
           LEFT JOIN writ_ledger.tenant_quota q USING(tenant)
           WHERE q.tenant IS NULL OR q.quota_limit<>c.quota OR c.prior<>coalesce(c.prev,q.outstanding)
            OR q.outstanding<>(SELECT count(*) FROM writ_ledger.execution_receipt t WHERE t.tenant=c.tenant AND t.outstanding_charge)
            OR c.projected<>(SELECT count(*) FROM pg_temp.receipts r WHERE (r.tenant,r.ord)=(c.tenant,c.ord) AND r.charge))
       OR EXISTS (SELECT FROM pg_temp.receipts r LEFT JOIN pg_temp.charges c USING(ord,tenant) WHERE c.tenant IS NULL) THEN
        RAISE EXCEPTION 'target quota or cumulative charge differs';
    END IF;

    IF EXISTS (SELECT FROM pg_temp.sink_doc d WHERE (d.doc->>'system',d.doc->>'database')=(
           (SELECT system_identifier::text FROM pg_control_system()),(SELECT oid::text FROM pg_database WHERE datname=current_database())))
       OR EXISTS (SELECT FROM (SELECT DISTINCT tenant,project FROM pg_temp.receipts) r
           LEFT JOIN writ_ledger.takeover_sink b USING(tenant,project)
           JOIN writ_migration.writer_admission a USING(tenant,project)
           WHERE b.sink_id IS NULL OR (SELECT count(*) FROM pg_temp.sink_doc d,LATERAL jsonb_array_elements(d.doc->'scopes') s
             WHERE (s->>'tenant',s->>'project',s->>'source_digest',s->>'staged_digest',s->>'epoch',s->>'sink_id',s->'accepting')=
                   (r.tenant,r.project,a.source_digest,a.staged_digest,a.epoch::text,b.sink_id,'false'::jsonb))<>1)
       OR EXISTS (SELECT FROM pg_temp.sink_doc d,LATERAL jsonb_array_elements(d.doc->'occupied') k
           JOIN pg_temp.ranges span ON (k->>0)::bigint BETWEEN span.dest AND span.dest::numeric+span.hi-span.lo)
       OR EXISTS (SELECT FROM pg_temp.sink_doc d,LATERAL jsonb_array_elements(d.doc->'occupied') k
           JOIN pg_temp.receipts r ON k->>1=encode(sha256(convert_to(jsonb_build_array(r.tenant,r.key)::text,'UTF8')),'hex')) THEN
        RAISE EXCEPTION 'independent sink scope, permit allocation or idempotency identity differs';
    END IF;

    IF EXISTS (SELECT FROM pg_temp.source_set s WHERE controlled_count<>(SELECT count(*) FROM pg_temp.outcomes o WHERE o.ord=s.ord))
       OR EXISTS (SELECT FROM pg_temp.outcomes o JOIN pg_temp.source_set s USING(ord)
          LEFT JOIN pg_temp.ranges a ON a.ord=o.ord AND o.original BETWEEN a.lo AND a.hi
          LEFT JOIN pg_temp.receipts r ON (r.ord,r.permit,r.tenant,r.project,r.key,r.fp)=(o.ord,o.permit,o.tenant,o.project,o.key,o.fp)
          WHERE o.ledger<>s.ledger OR a.ord IS NULL OR o.permit<>a.dest::numeric+o.original-a.lo OR r.ord IS NULL
             OR r.state='reserved' OR (r.state='observed_success' AND o.result<>'applied')
             OR (r.state='observed_failure' AND o.result<>'failed'))
       OR EXISTS (SELECT FROM pg_temp.receipts r LEFT JOIN pg_temp.outcomes o USING(ord,permit)
          WHERE r.state IN ('observed_success','observed_failure') AND o.ord IS NULL) THEN
        RAISE EXCEPTION 'controlled evidence or external permit binding differs';
    END IF;
END $$;

SELECT jsonb_build_object('target_sha256',(SELECT pin FROM pg_temp.target_baseline),
    'sources',(SELECT count(*) FROM pg_temp.source_set),
    'receipts',(SELECT count(*) FROM pg_temp.receipts),
    'next_permit',(SELECT following FROM pg_temp.alloc ORDER BY ord DESC LIMIT 1),
    'additional_outstanding',(SELECT coalesce(sum(projected),0) FROM pg_temp.charges),
    'applied',(SELECT count(*) FROM pg_temp.outcomes WHERE result='applied'),
    'failed',(SELECT count(*) FROM pg_temp.outcomes WHERE result='failed'),
    'unresolved_without_outcome',(SELECT count(*) FROM pg_temp.receipts r LEFT JOIN pg_temp.outcomes o USING(ord,permit)
        WHERE r.state IN ('dispatched','unknown_reconcile') AND o.ord IS NULL));
