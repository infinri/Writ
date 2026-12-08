BEGIN;
CREATE ROLE segment_operator;
GRANT USAGE ON SCHEMA writ_ledger TO segment_operator;
GRANT EXECUTE ON FUNCTION writ_ledger.close_audit_segment(text,text,text,text,bigint,bigint,bytea),
    writ_ledger.read_audit_segment(text,text,text,text,bigint,bigint,bytea) TO segment_operator;
INSERT INTO writ_migration.writer_admission VALUES
    ('segments','first',repeat('a',64),repeat('b',64),1,1),
    ('segments','second',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES
    ('segments','first','segment_operator'),('segments','second','segment_operator');
INSERT INTO writ_ledger.audit_segment_custodian VALUES ('segments','first','segment_operator');
INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code,recorded_at_us)
VALUES ('segments','first',1,'refusal','HISTORIC',NULL);
INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code)
SELECT 'segments','first',1,'refusal','DENIED' FROM generate_series(1,299);
INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code)
VALUES ('segments','second',1,'refusal','FOREIGN');
SET LOCAL SESSION AUTHORIZATION segment_operator;
DO $$
DECLARE
    zero bytea := decode(repeat('00',32),'hex');
    first_part writ_ledger.audit_segment;
    next_part writ_ledger.audit_segment;
    again writ_ledger.audit_segment;
    checked bytea;
    item record;
BEGIN
    first_part := writ_ledger.close_audit_segment('segments','first',repeat('a',64),repeat('b',64),1,0,zero);
    IF first_part.event_count IS DISTINCT FROM 256 OR first_part.latest_recorded_at_us IS NOT NULL THEN
        RAISE EXCEPTION 'historical audit range differs'; END IF;
    next_part := writ_ledger.close_audit_segment('segments','first',repeat('a',64),repeat('b',64),1,
        first_part.through_sequence,first_part.segment_digest);
    IF next_part.event_count IS DISTINCT FROM 44 OR next_part.previous_digest IS DISTINCT FROM first_part.segment_digest
       OR next_part.latest_recorded_at_us IS NULL THEN RAISE EXCEPTION 'next audit range differs'; END IF;
    checked := sha256(zero || convert_to(json_build_array('writ-pg-audit/1','segments','first',0,
        repeat('a',64),repeat('b',64),1,'segment_operator')::text,'UTF8'));
    FOR item IN SELECT * FROM writ_ledger.read_audit_segment('segments','first',repeat('a',64),repeat('b',64),
            1,0,first_part.segment_digest) ORDER BY seq LOOP
        IF convert_from(item.payload,'UTF8')::json->>2 <> 'first' THEN
            RAISE EXCEPTION 'foreign audit payload'; END IF;
        checked := sha256(checked || sha256(item.payload));
    END LOOP;
    IF checked IS DISTINCT FROM first_part.segment_digest THEN RAISE EXCEPTION 'invalid export'; END IF;
    again := writ_ledger.close_audit_segment('segments','first',repeat('a',64),repeat('b',64),1,0,zero);
    IF first_part IS DISTINCT FROM again THEN RAISE EXCEPTION 'audit replay differs'; END IF;
    IF writ_ledger.close_audit_segment('segments','first',repeat('a',64),repeat('b',64),1,
            next_part.through_sequence,next_part.segment_digest) IS DISTINCT FROM NULL THEN
        RAISE EXCEPTION 'unexpected empty segment'; END IF;
    BEGIN
        PERFORM writ_ledger.close_audit_segment('segments','second',repeat('a',64),repeat('b',64),1,0,zero);
        RAISE EXCEPTION 'unexpected cross-scope publication';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        PERFORM writ_ledger.close_audit_segment('segments','first',repeat('a',64),repeat('b',64),2,0,zero);
        RAISE EXCEPTION 'unexpected stale fence';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        PERFORM writ_ledger.close_audit_segment('segments','first',repeat('a',64),repeat('b',64),1,
            first_part.through_sequence,zero);
        RAISE EXCEPTION 'accepted wrong predecessor';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'audit predecessor differs' THEN RAISE; END IF;
    END;
    IF has_table_privilege(current_user,'writ_ledger.audit_event','DELETE') OR
       has_table_privilege(current_user,'writ_ledger.audit_segment','UPDATE') OR
       has_function_privilege(current_user,'writ_ledger.audit_segment_events(text,text,bigint,bigint)','EXECUTE') THEN
       RAISE EXCEPTION 'unexpected audit privileges';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;
-- Represent an integrity fault in the privileged storage layer, then read the
-- original receipt via the custodian. The production role cannot edit history.
INSERT INTO writ_ledger.failure_record
SELECT min(sequence),'reserve','body','test','UNAVAILABLE','no_change','no_change',false
FROM writ_ledger.audit_event WHERE tenant='segments' AND project='first';
SET LOCAL SESSION AUTHORIZATION segment_operator;
DO $$
BEGIN
    PERFORM writ_ledger.close_audit_segment('segments','first',repeat('a',64),repeat('b',64),1,0,
        decode(repeat('00',32),'hex'));
    RAISE EXCEPTION 'missed changed failure detail';
EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'closed audit range changed' THEN RAISE; END IF;
END;
$$;
ROLLBACK;
