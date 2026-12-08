-- Roll back this fixture, including its simulated audit write failure.
BEGIN;
DO $case$
BEGIN
    IF writ_ledger.approval_instant('0000-02-29T00:00:00Z') >= writ_ledger.approval_instant('0000-03-01T00:00:00Z')
       OR writ_ledger.approval_instant('1969-12-31T23:59:59.999999999Z') <> -1
       OR writ_ledger.approval_instant('9999-12-31T23:59:59.999999999Z') <> 253402300799999999999 THEN
        RAISE EXCEPTION 'canonical approval instant differs from kernel range';
    END IF;
END
$case$;
-- An earlier SQL writer could admit this digest-matched ordinary context.
WITH old AS (
    SELECT jsonb_build_object('context','writ.approval-request-context.v1','delegation_chain','unavailable',
        'request_id','bad-window','tenant_id','integration','project_id','approval',
        'created_at','1970-01-01T00:00:00Z','expires_at','2026-02-31T00:00:00Z',
        'request_fingerprint','request','policy_bundle_sha','policy')::text AS body
), inserted AS (
    INSERT INTO writ_ledger.approval_request
    SELECT 'bad-window','integration','approval',body,'sha256:' || encode(sha256(convert_to(body,'UTF8')),'hex'),
           '1970-01-01T00:00:00Z','2026-02-31T00:00:00Z','pending' FROM old RETURNING request_id
), event AS (
    INSERT INTO writ_ledger.audit_event(tenant,project,epoch,event_class,code)
    SELECT 'integration','approval',1,'approval','request_created' FROM inserted RETURNING sequence
)
INSERT INTO writ_ledger.approval_request_event
SELECT sequence,'bad-window','request','policy','writ-provenance-2' FROM event;
CREATE TRIGGER fixture_suppress_expiry_event BEFORE INSERT ON writ_ledger.approval_expiry_event
FOR EACH ROW WHEN (NEW.request_id='expiry-b') EXECUTE FUNCTION writ_ledger.fixture_suppress_request_event();
SET SESSION AUTHORIZATION fixture_worker;
DO $writer$
DECLARE
    id text;
    body text;
    deadline text;
BEGIN
    FOREACH deadline IN ARRAY ARRAY['not-a-time','2026-02-31T00:00:00Z',
                                    '1969-12-31T23:59:59Z','1970-01-01T00:00:00Z'] LOOP
        body := jsonb_build_object('context','writ.approval-request-context.v1','delegation_chain','unavailable',
            'request_id','invalid-new','tenant_id','integration','project_id','approval','created_at','1970-01-01T00:00:00Z',
            'expires_at',deadline,'request_fingerprint','request','policy_bundle_sha','policy')::text;
        BEGIN
            PERFORM writ_ledger.record_approval_request('integration','approval',repeat('a',64),repeat('b',64),1,
                'invalid-new',body,'sha256:' || encode(sha256(convert_to(body,'UTF8')),'hex'),
                '1970-01-01T00:00:00Z',deadline,'request','policy');
            RAISE EXCEPTION 'invalid time window admitted';
        EXCEPTION WHEN check_violation THEN
            IF SQLERRM <> 'ordinary pending approval context required' THEN RAISE; END IF;
        END;
    END LOOP;
    FOREACH id IN ARRAY ARRAY['expiry-a','expiry-b'] LOOP
        body := jsonb_build_object('context','writ.approval-request-context.v1','delegation_chain','unavailable',
            'request_id',id,'tenant_id','integration','project_id','approval','created_at','1970-01-01T00:00:00Z',
            'expires_at','1970-01-01T00:00:00.000000001Z','request_fingerprint','request','policy_bundle_sha','policy')::text;
        PERFORM writ_ledger.record_approval_request('integration','approval',repeat('a',64),repeat('b',64),1,
            id,body,'sha256:' || encode(sha256(convert_to(body,'UTF8')),'hex'),
            '1970-01-01T00:00:00Z','1970-01-01T00:00:00.000000001Z','request','policy');
    END LOOP;
    PERFORM writ_ledger.raise_floor('integration','approval',repeat('a',64),repeat('b',64),1,0,1);
    BEGIN
        PERFORM writ_ledger.expire_pending_approvals('integration','approval',repeat('a',64),repeat('b',64),1,
            '1970-01-01T00:00:00.000000002Z');
        RAISE EXCEPTION 'future cutoff accepted';
    EXCEPTION WHEN check_violation THEN
        IF SQLERRM <> 'approval expiry requires a persisted trusted time' THEN RAISE; END IF;
    END;
    BEGIN
        PERFORM writ_ledger.expire_pending_approvals('integration','approval',repeat('a',64),repeat('b',64),1,
            '1970-01-01T00:00:00.000000001Z');
        RAISE EXCEPTION 'suppressed expiry event committed';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'approval expiry event did not persist' THEN RAISE; END IF;
    END;
END
$writer$;
RESET SESSION AUTHORIZATION;
DO $owner$
BEGIN
    IF (SELECT count(*) FROM writ_ledger.approval_request WHERE request_id IN ('expiry-a','expiry-b') AND status='pending') <> 2
       OR EXISTS (SELECT FROM writ_ledger.approval_expiry_event)
       OR EXISTS (SELECT FROM writ_ledger.audit_event WHERE code='expired') THEN
        RAISE EXCEPTION 'an incomplete expiry transaction changed durable state';
    END IF;
END
$owner$;
DROP TRIGGER fixture_suppress_expiry_event ON writ_ledger.approval_expiry_event;
SET SESSION AUTHORIZATION fixture_worker;
DO $retry$
BEGIN
    IF (SELECT expired FROM writ_ledger.expire_pending_approvals('integration','approval',repeat('a',64),repeat('b',64),
            1,'1970-01-01T00:00:00.000000001Z')) IS DISTINCT FROM 2 THEN
        RAISE EXCEPTION 'historical malformed request blocked valid expiry';
    END IF;
END
$retry$;
RESET SESSION AUTHORIZATION;
DO $history$
BEGIN
    IF (SELECT status FROM writ_ledger.approval_request WHERE request_id='bad-window') IS DISTINCT FROM 'pending'
       OR EXISTS (SELECT FROM writ_ledger.approval_expiry_event WHERE request_id='bad-window') THEN
        RAISE EXCEPTION 'invalid historical approval was rewritten';
    END IF;
END
$history$;
ROLLBACK;
