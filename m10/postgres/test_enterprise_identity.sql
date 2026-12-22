BEGIN;
SET LOCAL TIME ZONE 'UTC';
CREATE ROLE identity_test_registrar;
CREATE ROLE identity_test_verifier;
GRANT USAGE ON SCHEMA writ_ledger TO identity_test_registrar, identity_test_verifier;
INSERT INTO writ_ledger.scope_role VALUES ('integration','approval','identity_test_registrar'),
 ('integration','approval','identity_test_verifier');
INSERT INTO writ_ledger.enterprise_identity_profile VALUES ('integration','approval','https://id.invalid','client',
 'identity_test_verifier','identity_test_registrar','step-up',ARRAY['mfa'],120);
GRANT EXECUTE ON FUNCTION writ_ledger.enterprise_enroll(text,text,text,text,bigint,uuid,text,text,text,boolean),
 writ_ledger.begin_enterprise_challenge(text,text,text,text,bigint,uuid,uuid,text,text),
 writ_ledger.verify_enterprise_challenge(text,text,text,text,bigint,uuid,uuid,text,text,text,text,text,text[],bigint,bigint,text)
 TO identity_test_registrar,identity_test_verifier,fixture_worker;
GRANT EXECUTE ON FUNCTION writ_ledger.enterprise_link_enrollment(text,text,text,text,bigint,uuid,jsonb),
 writ_ledger.begin_enterprise_review(text,text,text,text,bigint,uuid,uuid,text,text,text),
 writ_ledger.read_enterprise_review(text,text,text,text,bigint,uuid,text) TO identity_test_registrar,identity_test_verifier;
SELECT gen_random_uuid() AS enrollment,gen_random_uuid() AS operation,
    floor(extract(epoch FROM statement_timestamp()))::bigint AS now_s,
    to_char(statement_timestamp()-interval '3 seconds','YYYY-MM-DD"T"HH24:MI:SS"Z"') AS created_at,
    to_char(statement_timestamp()+interval '5 minutes','YYYY-MM-DD"T"HH24:MI:SS"Z"') AS expires_at \gset
SELECT jsonb_build_object('context','writ.approval-request-context.v1','delegation_chain','unavailable',
    'requester',jsonb_build_object('issuer','ingress','subject','requester'),'agent',NULL,
    'request_id','oidc-approval','tenant_id','integration','project_id','approval','created_at',:'created_at',
    'expires_at',:'expires_at','request_fingerprint','request','policy_bundle_sha','policy')::text AS body \gset
SELECT 'sha256:'||encode(sha256(convert_to(:'body','UTF8')),'hex') AS digest \gset
SET SESSION AUTHORIZATION fixture_worker;
SELECT * FROM writ_ledger.record_approval_request('integration','approval',repeat('a',64),repeat('b',64),1,
    'oidc-approval',:'body',:'digest',:'created_at',:'expires_at','request','policy');
SELECT writ_ledger.raise_floor('integration','approval',repeat('a',64),repeat('b',64),1,:now_s,0);
-- Division by zero fails the fixture on an unexpected result (including missing positive evidence).
PREPARE enroll(text,boolean) AS SELECT writ_ledger.enterprise_enroll('integration','approval',repeat('a',64),repeat('b',64),
    1,:'enrollment','https://id.invalid',$1,'credential-1',$2) AS accepted;
EXECUTE enroll('human-1',false) \gset wrong_
SELECT 1/(NOT :'wrong_accepted'::boolean)::integer;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION identity_test_registrar;
EXECUTE enroll('human-1',false) \gset new_
EXECUTE enroll('human-1',false) \gset retry_
EXECUTE enroll('other-human',false) \gset other_
PREPARE links(uuid,jsonb) AS SELECT writ_ledger.enterprise_link_enrollment('integration','approval',repeat('a',64),
    repeat('b',64),1,$1,$2) AS ok;
EXECUTE links(:'enrollment','[]') \gset links_
SELECT 1/:'links_ok'::boolean::integer;
SELECT gen_random_uuid() AS excluded_enrollment \gset
SELECT writ_ledger.enterprise_enroll('integration','approval',repeat('a',64),repeat('b',64),1,:'excluded_enrollment',
    'https://id.invalid','other','cred-2',false);
EXECUTE links(:'excluded_enrollment','[{"issuer":"ingress","subject":"requester"}]') \gset excluded_
SELECT 1/:'excluded_ok'::boolean::integer;
SELECT 1/(:'new_accepted'::boolean AND :'retry_accepted'::boolean AND NOT :'other_accepted'::boolean)::integer;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION identity_test_verifier;
PREPARE challenge(bigint,text,text) AS SELECT writ_ledger.begin_enterprise_review('integration','approval',
    repeat('a',64),repeat('b',64),$1,:'operation',:'enrollment','oidc-approval',$2,$3) AS nonce;
EXECUTE challenge(1,:'digest','approved') \gset
EXECUTE challenge(1,:'digest','approved') \gset same_
SELECT 1/(:'nonce'=:'same_nonce')::integer;
SELECT 1/(writ_ledger.begin_enterprise_review('integration','approval',repeat('a',64),repeat('b',64),1,:'operation',
    :'enrollment','oidc-approval',:'digest','denied') IS NULL)::integer;
SELECT 1/(writ_ledger.begin_enterprise_review('integration','approval',repeat('a',64),repeat('b',64),1,gen_random_uuid(),
    :'excluded_enrollment','oidc-approval',:'digest','approved') IS NULL)::integer;
PREPARE verify(text,text,text[],bigint,bigint) AS SELECT writ_ledger.verify_enterprise_challenge(
    'integration','approval',repeat('a',64),repeat('b',64),1,:'operation',:'nonce',$1,'client',$2,'credential-1',
    'step-up',$3,$4,$5,'sha256:'||repeat('a',64)) AS ok;
EXECUTE verify('wrong','human-1',ARRAY['mfa'],:now_s,:now_s+120) \gset issuer_
EXECUTE verify('https://id.invalid','other-human',ARRAY['mfa'],:now_s,:now_s+120) \gset subject_
EXECUTE verify('https://id.invalid','human-1',ARRAY['password'],:now_s,:now_s+120) \gset factor_
EXECUTE verify('https://id.invalid','human-1',ARRAY['mfa'],:now_s-120,:now_s+120) \gset stale_
EXECUTE verify('https://id.invalid','human-1',ARRAY['mfa'],:now_s,:now_s) \gset expired_
SELECT 1/(NOT (:'issuer_ok'::boolean OR :'subject_ok'::boolean OR :'factor_ok'::boolean
    OR :'stale_ok'::boolean OR :'expired_ok'::boolean))::integer;
SELECT floor(extract(epoch FROM statement_timestamp()))::bigint AS verified_s \gset
EXECUTE verify('https://id.invalid','human-1',ARRAY['mfa'],:verified_s,:verified_s+120) \gset good_
EXECUTE verify('https://id.invalid','human-1',ARRAY['mfa'],:verified_s,:verified_s+120) \gset replay_
SELECT 1/(:'good_ok'::boolean AND :'replay_ok'::boolean)::integer;
PREPARE review AS SELECT verdict,subject_id FROM writ_ledger.read_enterprise_review('integration','approval',
    repeat('a',64),repeat('b',64),1,:'operation','sha256:'||repeat('a',64));
EXECUTE review \gset bound_
SELECT 1/(:'bound_verdict'='approved' AND :'bound_subject_id'='human-1')::integer;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION identity_test_registrar;
EXECUTE enroll('human-1',true) \gset off_
EXECUTE enroll('human-1',false) \gset reenable_
SELECT 1/(:'off_accepted'::boolean AND NOT :'reenable_accepted'::boolean)::integer;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION identity_test_verifier;
EXECUTE verify('https://id.invalid','human-1',ARRAY['mfa'],:verified_s,:verified_s+120) \gset revoked_
SELECT 1/(NOT :'revoked_ok'::boolean)::integer;
SELECT 1/(count(*)=0)::integer FROM writ_ledger.read_enterprise_review('integration','approval',repeat('a',64),
    repeat('b',64),1,:'operation','sha256:'||repeat('a',64));
RESET SESSION AUTHORIZATION;
SELECT 1/((SELECT count(*) FROM writ_ledger.enterprise_challenge WHERE verified_by='identity_test_verifier')=1)::integer;
ROLLBACK;
