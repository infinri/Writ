-- Existing worker grants can only admit the ordinary approval source.
BEGIN;
-- Preserve a pending context admitted by an older writer with its creation evidence.
WITH old AS (
    SELECT '{"context":"writ.approval-request-context.v2","delegation_chain":{},"request_id":"pre-lineage"}'::text AS body
), inserted AS (
    INSERT INTO writ_ledger.approval_request
    SELECT 'pre-lineage','integration','approval',body,
           'sha256:' || encode(sha256(convert_to(body,'UTF8')),'hex'),'1970-01-01T00:00:00Z','1970-01-01T00:00:00.000000001Z','pending' FROM old
    RETURNING request_id
), event AS (
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code)
    SELECT 'integration','approval',1,'approval','request_created' FROM inserted RETURNING sequence
)
INSERT INTO writ_ledger.approval_request_event
SELECT sequence,'pre-lineage','request','policy','writ-provenance-2' FROM event;
SET SESSION AUTHORIZATION fixture_worker;
DO $case$
DECLARE
    plain jsonb := jsonb_build_object('context','writ.approval-request-context.v1',
        'delegation_chain','unavailable','request_id','ordinary-shape','tenant_id','integration',
        'project_id','approval','created_at','1970-01-01T00:00:00Z','expires_at','1970-01-01T00:00:00.000000001Z',
        'request_fingerprint','request','policy_bundle_sha','policy');
    candidate text;
BEGIN
    FOR candidate IN SELECT value::text FROM unnest(ARRAY[
        plain || '{"delegation_chain":{"contract":"writ-approval-lineage/1"}}'::jsonb,
        plain || '{"context":"writ.approval-request-context.v2"}'::jsonb,
        plain || '{"recovery_lineage":{}}'::jsonb,
        plain || '{"tenant_id":"other"}'::jsonb
    ]) value LOOP
        BEGIN
            PERFORM writ_ledger.record_approval_request('integration','approval',repeat('a',64),repeat('b',64),1,
                'ordinary-shape',candidate,'sha256:' || encode(sha256(convert_to(candidate,'UTF8')),'hex'),
                '1970-01-01T00:00:00Z','1970-01-01T00:00:00.000000001Z','request','policy');
            RAISE EXCEPTION 'unexpected ordinary approval admission';
        EXCEPTION WHEN check_violation THEN
            IF SQLERRM <> 'ordinary pending approval context required' THEN RAISE; END IF;
        END;
    END LOOP;
    candidate := (plain || '{"request_id":"pre-lineage"}'::jsonb)::text;
    BEGIN
        PERFORM writ_ledger.record_approval_request('integration','approval',repeat('a',64),repeat('b',64),1,
            'pre-lineage',candidate,'sha256:' || encode(sha256(convert_to(candidate,'UTF8')),'hex'),
            '1970-01-01T00:00:00Z','1970-01-01T00:00:00.000000001Z','request','policy');
        RAISE EXCEPTION 'unexpected replay of historical lineage';
    EXCEPTION WHEN check_violation THEN
        IF SQLERRM <> 'stored approval requires its originating authority' THEN RAISE; END IF;
    END;
END
$case$;
RESET SESSION AUTHORIZATION;
DO $check$
BEGIN
    IF EXISTS (SELECT FROM writ_ledger.approval_request WHERE request_id='ordinary-shape') THEN
        RAISE EXCEPTION 'invalid record persisted';
    END IF;
END
$check$;
ROLLBACK;
