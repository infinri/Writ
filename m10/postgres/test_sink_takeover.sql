BEGIN;
CREATE ROLE test_sink_login;
GRANT USAGE ON SCHEMA writ_ledger TO test_sink_login;
INSERT INTO writ_ledger.scope_role VALUES ('enterprise','active','fixture_takeover'),
    ('enterprise','active','test_sink_login') ON CONFLICT DO NOTHING;
INSERT INTO writ_ledger.takeover_sink VALUES ('enterprise','active','fixture-independent-sink','test_sink_login');
GRANT EXECUTE ON FUNCTION writ_ledger.request_sink_drain(text,text,text,text,bigint,uuid),
    writ_ledger.acknowledge_sink_drain(text,text,text,text,bigint,uuid,text,uuid,text)
    TO fixture_takeover,test_sink_login,fixture_worker;
SELECT gen_random_uuid() AS operation, gen_random_uuid() AS receipt \gset
SELECT source_digest AS s,staged_digest AS g,epoch AS e FROM writ_migration.writer_admission
    WHERE tenant='enterprise' AND project='active' \gset
PREPARE request AS SELECT writ_ledger.request_sink_drain('enterprise','active',:'s',:'g',:e,:'operation') AS sink;
PREPARE ack(text,uuid) AS SELECT writ_ledger.acknowledge_sink_drain('enterprise','active',:'s',:'g',:e,
    :'operation',$1,$2,'sha256:'||repeat('f',64)) AS ok;
SET SESSION AUTHORIZATION fixture_takeover;
EXECUTE request \gset
SELECT 1/(:'sink'='fixture-independent-sink')::integer;
EXECUTE ack(:'sink',:'receipt') \gset wrong_
SELECT 1/(NOT :'wrong_ok'::boolean)::integer;
DO $$
DECLARE d record;
BEGIN
    -- The independently configured sink must acknowledge even though the SQL writer is otherwise eligible.
    BEGIN
        PERFORM * FROM writ_ledger.advance_accounted_fence('enterprise','active',repeat('a',64),repeat('b',64),1,gen_random_uuid());
        RAISE EXCEPTION 'missing sink drain was accepted';
    EXCEPTION WHEN check_violation THEN
        IF SQLERRM <> 'configured sink drain required' THEN RAISE; END IF;
    END;
END;
$$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION test_sink_login;
EXECUTE ack('unrelated',:'receipt') \gset other_
EXECUTE ack(:'sink',:'receipt') \gset ack_
EXECUTE ack(:'sink',gen_random_uuid()) \gset conflict_
SELECT 1/(NOT :'other_ok'::boolean AND :'ack_ok'::boolean AND NOT :'conflict_ok'::boolean)::integer;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION fixture_takeover;
SELECT 1/(count(*)=1)::integer FROM writ_ledger.advance_accounted_fence('enterprise','active',:'s',:'g',:e,:'operation');
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION test_sink_login;
EXECUTE ack(:'sink',:'receipt') \gset retry_
SELECT 1/:'retry_ok'::boolean::integer;
RESET SESSION AUTHORIZATION;
ROLLBACK;
