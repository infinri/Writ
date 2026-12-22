#!/bin/sh
# Run the PostgreSQL TLS tests against a fresh PostgreSQL 17.12 cluster.
set -eu
umask 077

fixture=$(mktemp -d "${TMPDIR:-/tmp}/writ-m10-tls.XXXXXX")
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
schema=${WRIT_TEST_PG_SCHEMA_DIR:-$project}
pgbin=${WRIT_M10_TEST_PGBIN:-$(pg_config --bindir)}
port=${WRIT_M10_TEST_PORT:-35429}

pg() { "$pgbin/$@"; }
owner_sql() {
    pg psql -X -v ON_ERROR_STOP=1 -h "$fixture/socket" -p "$port" -U fixture_owner postgres "$@"
}
cleanup() {
    trap - EXIT HUP INT TERM
    if [ -e "$fixture/data/postmaster.pid" ]; then
        pg pg_ctl -D "$fixture/data" -m fast -w stop
    fi
    # These generated credentials and this cluster belong solely to this run.
    rm -rf -- "$fixture"
}
trap cleanup EXIT HUP INT TERM

mkdir "$fixture/socket"
pg initdb -D "$fixture/data" --username=fixture_owner --auth=peer --locale=C --encoding=UTF8 > "$fixture/init.log"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Writ M10 disposable CA' \
    -keyout "$fixture/ca.key" -out "$fixture/ca.pem" > "$fixture/cert.log" 2>&1
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Writ M10 unrelated CA' \
    -keyout "$fixture/wrong-ca.key" -out "$fixture/wrong-ca.pem" >> "$fixture/cert.log" 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj '/CN=localhost' \
    -keyout "$fixture/server.key" -out "$fixture/server.csr" >> "$fixture/cert.log" 2>&1
printf '%s\n' 'subjectAltName=DNS:localhost' 'extendedKeyUsage=serverAuth' > "$fixture/server.ext"
openssl x509 -req -in "$fixture/server.csr" -CA "$fixture/ca.pem" -CAkey "$fixture/ca.key" \
    -days 2 -CAcreateserial -extfile "$fixture/server.ext" -out "$fixture/server.pem" >> "$fixture/cert.log" 2>&1

cat > "$fixture/data/pg_hba.conf" <<'HBA'
hostssl fixture_effect fixture_observer,fixture_worker 127.0.0.1/32 scram-sha-256
hostssl fixture_effect fixture_observer,fixture_worker ::1/128 scram-sha-256
local replication fixture_owner peer map=writfixture
local all fixture_owner,fixture_history,retention_custodian,retention_verifier,retention_holder peer map=writfixture
hostssl postgres fixture_m4,fixture_migrator,fixture_worker,fixture_readonly,fixture_takeover,fixture_observer 127.0.0.1/32 scram-sha-256
hostssl postgres fixture_m4,fixture_migrator,fixture_worker,fixture_readonly,fixture_takeover,fixture_observer ::1/128 scram-sha-256
HBA
for login in fixture_owner fixture_history retention_custodian retention_verifier retention_holder; do
    printf 'writfixture %s %s\n' "$(id -un)" "$login"
done > "$fixture/data/pg_ident.conf"
cat >> "$fixture/data/postgresql.conf" <<CONFIG
port = $port
listen_addresses = 'localhost'
unix_socket_directories = '$fixture/socket'
shared_buffers = '16MB'
ssl = on
ssl_cert_file = '$fixture/server.pem'
ssl_key_file = '$fixture/server.key'
password_encryption = 'scram-sha-256'
CONFIG

pg pg_ctl -D "$fixture/data" -l "$fixture/server.log" -w start
owner_sql -Atc 'SELECT version()'
owner_sql -f "$schema/writer_admission.sql" -f "$schema/ledger_foundation.sql" \
    -f "$schema/enterprise_accounting.sql"
owner_sql <<'SQL'
CREATE ROLE fixture_previous_worker NOLOGIN;
GRANT EXECUTE ON FUNCTION writ_ledger.append_audit(text,text,text,text,bigint,text,text,text,text,text,text),
    writ_ledger.read_accounted_fence(text,text,text,text,bigint,bigint,uuid) TO fixture_previous_worker;
INSERT INTO writ_migration.writer_admission VALUES ('pre-upgrade','project',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.tenant_quota VALUES ('pre-upgrade',2,0);
INSERT INTO writ_ledger.execution_receipt (tenant,project,idempotency_key,fingerprint,status)
VALUES ('pre-upgrade','project','original','sha256:' || repeat('f',64),'reserved');
INSERT INTO writ_ledger.audit_event (tenant,project,epoch,event_class,code)
VALUES ('pre-upgrade','project',1,'refusal','ORIGINAL_REFUSAL');
SQL
owner_sql -f "$schema/enterprise_lifecycle.sql"
owner_sql -c 'CREATE ROLE fixture_previous_observer NOLOGIN; GRANT EXECUTE ON FUNCTION writ_ledger.observe_execution(text,text,text,text,bigint,text,text,text), writ_ledger.read_pending_execution(text,text,text,text,bigint), writ_ledger.reconcile_execution(text,text,text,text,bigint,text[],text[],bigint[],text[]) TO fixture_previous_observer'
owner_sql -f "$schema/scanned_reconciliation.sql" -f "$schema/observed_permit.sql" -f "$schema/approval_requests.sql" -f "$schema/ordinary_approval_context.sql" -f "$schema/approval_expiry.sql" -f "$schema/approval_window.sql" -f "$schema/enterprise_identity.sql" -f "$schema/enterprise_review.sql" -f "$schema/sink_takeover.sql" -f "$schema/sink_dispatch.sql" -f "$schema/key_registry.sql" -f "$schema/sealed_receipt.sql" -f "$schema/acceptance_policy.sql" -f "$schema/allow_reservation.sql" -f "$schema/allow_dispatch.sql" -f "$schema/m4_ceremony.sql" -f "$schema/m4_grant_use.sql" -f "$schema/m4_revocation.sql" -f "$schema/m4_read_session.sql"
owner_sql -c 'GRANT EXECUTE ON FUNCTION writ_ledger.reserve_allowed(text,text,text,text,bigint,text,text,text,text,text,text),
    writ_ledger.dispatch_reserved_allow(text,text,text,text,bigint,text,text,text,text,text,text) TO fixture_previous_worker'
owner_sql -f "$schema/workflow_authority.sql"
test "$(owner_sql -Atc "SELECT NOT has_function_privilege('fixture_previous_worker',
    'writ_ledger.reserve_allowed(text,text,text,text,bigint,text,text,text,text,text,text)','EXECUTE')
    AND NOT has_function_privilege('fixture_previous_worker',
    'writ_ledger.dispatch_reserved_allow(text,text,text,text,bigint,text,text,text,text,text,text)','EXECUTE')")" = t
test "$(owner_sql -Atc "SELECT has_function_privilege('fixture_previous_observer','writ_ledger.observe_execution(text,text,text,text,bigint,text,text,text)','EXECUTE')")" = t
test "$(owner_sql -Atc "
    SELECT count(*) FROM writ_ledger.execution_receipt r JOIN writ_ledger.tenant_quota q USING (tenant)
    JOIN writ_ledger.audit_event a USING (tenant,project)
    WHERE r.tenant = 'pre-upgrade' AND r.idempotency_key = 'original' AND r.status = 'reserved'
      AND r.permit IS NULL AND q.outstanding = 1 AND a.code = 'ORIGINAL_REFUSAL'")" = 1
test "$(owner_sql -Atc "
    SELECT has_function_privilege('fixture_previous_worker',
        'writ_ledger.append_audit(text,text,text,text,bigint,text,text,text,text,text,text)', 'EXECUTE')
       AND has_function_privilege('fixture_previous_worker',
        'writ_ledger.read_accounted_fence(text,text,text,text,bigint,bigint,uuid)', 'EXECUTE')
       AND NOT has_function_privilege('fixture_previous_worker',
        'writ_ledger.observe_execution(text,text,text,text,bigint,text,text,text)', 'EXECUTE')
       AND NOT has_function_privilege('fixture_previous_worker',
        'writ_ledger.reconcile_execution(text,text,text,text,bigint,text[],text[],bigint[],text[])', 'EXECUTE')
       AND NOT has_function_privilege('fixture_previous_worker',
        'writ_ledger.record_approval_request(text,text,text,text,bigint,text,text,text,text,text,text,text)', 'EXECUTE')
       AND NOT has_table_privilege('fixture_previous_worker','writ_ledger.approval_request','INSERT')")" = t
owner_sql -f "$schema/audit_segments.sql" -f "$project/test_audit_segments.sql" -f "$schema/audit_retention.sql"
owner_sql <<'SQL'
INSERT INTO writ_ledger.key_registry VALUES('ingress/pre-audit','ingress','sha256:'||repeat('0',64));
INSERT INTO writ_ledger.scope_role VALUES ('pre-upgrade','project','fixture_previous_worker'),
    ('pre-upgrade','project','fixture_previous_observer');
INSERT INTO writ_ledger.enterprise_identity_profile VALUES ('pre-upgrade','project','https://historical.invalid',
    'audience','fixture_previous_observer','fixture_previous_worker','step-up',ARRAY['mfa'],60);
INSERT INTO writ_ledger.enterprise_enrollment(enrollment,tenant,project,issuer,subject_id,credential,
    permission,enrolled_by,enrolled_epoch) VALUES ('74e8955e-17a9-45a9-bf4e-2513161e7f40',
    'pre-upgrade','project','https://historical.invalid','historical-subject','historical-credential',
    'approver','fixture_previous_worker',1);
SQL
owner_sql -f "$schema/security_owner_audit.sql"
owner_sql -c 'GRANT EXECUTE ON FUNCTION writ_ledger.reserve_sealed_allow(text,text,text,text,bigint,text,text,text,text,text,bigint) TO fixture_previous_worker'
owner_sql -c "INSERT INTO writ_ledger.m4_grant_use(tenant,project,grant_label,idempotency_key)
    VALUES ('pre-upgrade','project','approval/historical','original')"
promotion_baseline=$(owner_sql -Atc "SELECT encode(sha256(writ_ledger.read_enterprise_fact(a.audit_seq)),'hex')
    FROM writ_ledger.enterprise_audit_anchor a WHERE a.tenant='pre-upgrade' AND a.kind='enrollment'")
test -n "$promotion_baseline"
owner_sql -f "$schema/protected_promotion.sql" -f "$schema/m4_grant_lineage.sql" \
    -f "$schema/promotion_bindings.sql" -f "$schema/ordinary_transition.sql" -f "$schema/delegated_promotion.sql" -f "$schema/delegated_approval.sql" -f "$schema/human_signoff.sql" -f "$schema/quorum_promotion.sql" -f "$schema/m4_grant_use.sql"
test "$(owner_sql -Atc "SELECT encode(sha256(writ_ledger.read_enterprise_fact(a.audit_seq)),'hex')
    FROM writ_ledger.enterprise_audit_anchor a WHERE a.tenant='pre-upgrade' AND a.kind='enrollment'")" = "$promotion_baseline"
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.m4_grant_use u
    JOIN writ_ledger.execution_receipt r ON (r.tenant,r.idempotency_key)=(u.tenant,u.execution_key)
    WHERE u.tenant='pre-upgrade' AND u.grant_label='approval/historical' AND u.promotion_key IS NULL")" = 1
test "$(owner_sql -Atc "SELECT has_function_privilege('fixture_previous_worker',
    'writ_ledger.reserve_sealed_allow(text,text,text,text,bigint,text,text,text,text,text,bigint)','EXECUTE')
    AND NOT EXISTS (SELECT FROM pg_proc f JOIN pg_namespace n ON n.oid=f.pronamespace
      WHERE n.nspname='writ_ledger' AND f.proname IN ('reserve_allowed_body','dispatch_reserved_allow_body',
      'commit_protected_promotion','commit_ordinary_transition','publish_evaluator') AND has_function_privilege('fixture_previous_worker',f.oid,'EXECUTE'))")" = t

test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.enterprise_audit_anchor a JOIN writ_ledger.audit_event e
    ON a.audit_seq=e.sequence WHERE a.tenant='pre-upgrade' AND a.kind='enrollment'
    AND a.historical AND e.recorded_at_us IS NULL AND writ_ledger.read_enterprise_fact(e.sequence) IS NOT NULL")" = 1
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.enterprise_audit_facts WHERE source_id='ingress/pre-audit'")" = 0
(
    export PATH="$pgbin:$PATH" PGHOST="$fixture/socket" PGPORT="$port" PGUSER=fixture_owner PGDATABASE=postgres
    python3 -B "$project/test_audit_retention.py"
)
owner_sql -f "$project/test_writer_admission.sql" -f "$project/test_enterprise_accounting.sql"
(
    export PATH="$pgbin:$PATH" LC_ALL=C
    export PGHOST="$fixture/socket" PGPORT="$port" PGUSER=fixture_owner PGDATABASE=postgres
    python3 -B "$project/test_concurrency.py"
    python3 -B "$project/test_fence_receipt.py"
    python3 -B "$project/test_enterprise_contention.py"
    python3 -B "$project/test_sqlite_copy.py"
)
m4_password=$(openssl rand -hex 20)
migrator_password=$(openssl rand -hex 20)
worker_password=$(openssl rand -hex 20)
readonly_password=$(openssl rand -hex 20)
takeover_password=$(openssl rand -hex 20)
observer_password=$(openssl rand -hex 20)
owner_sql <<SQL
CREATE ROLE fixture_observer LOGIN PASSWORD '$observer_password' IN ROLE fixture_previous_observer;
GRANT USAGE ON SCHEMA writ_ledger TO fixture_observer;
CREATE ROLE fixture_m4 LOGIN PASSWORD '$m4_password';
CREATE ROLE fixture_migrator LOGIN PASSWORD '$migrator_password';
CREATE ROLE fixture_worker LOGIN PASSWORD '$worker_password';
CREATE ROLE fixture_readonly LOGIN PASSWORD '$readonly_password';
CREATE ROLE fixture_takeover LOGIN PASSWORD '$takeover_password';
ALTER ROLE fixture_readonly SET default_transaction_read_only = on;
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE postgres TO fixture_m4, fixture_migrator, fixture_worker, fixture_readonly, fixture_takeover, fixture_observer;
GRANT USAGE ON SCHEMA writ_migration TO fixture_migrator;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA writ_migration TO fixture_migrator;
GRANT SELECT, UPDATE ON writ_migration.writer_admission TO fixture_migrator;
GRANT SELECT, INSERT ON writ_migration.fence_receipt TO fixture_migrator;
GRANT USAGE ON SCHEMA writ_ledger TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_ledger.read_floor(text,text,text,text,bigint),
    writ_ledger.raise_floor(text,text,text,text,bigint,bigint,integer),
    writ_ledger.append_audit(text,text,text,text,bigint,text,text,text,text,text,text)
    TO fixture_worker;
INSERT INTO writ_migration.writer_admission (tenant, project, source_digest, staged_digest, epoch)
SELECT 'integration', project, repeat('a', 64), repeat('b', 64), 1
FROM (VALUES ('admission'), ('replay'), ('worker'), ('other'), ('race'), ('rollback'), ('commit-failure'), ('no-admission')) AS seeds(project);
INSERT INTO writ_migration.writer_admission (tenant, project, source_digest, staged_digest, epoch, admitted_epoch)
VALUES ('integration','approval',repeat('a',64),repeat('b',64),1,1),
       ('integration','failure-audit',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES ('integration','approval','fixture_worker'), ('integration','failure-audit','fixture_worker');
GRANT EXECUTE ON FUNCTION writ_ledger.record_failure(text,text,text,text,bigint,text,text,text,text,text,text,text,boolean)
TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_ledger.record_approval_request(text,text,text,text,bigint,text,text,text,text,text,text,text),
    writ_ledger.expire_pending_approvals(text,text,text,text,bigint,text) TO fixture_worker;
INSERT INTO writ_ledger.approval_request VALUES
    ('denied','integration','approval','original','original','before','later','denied'),
    ('other-scope','integration','other','private','private','before','later','denied');
CREATE FUNCTION writ_ledger.fixture_suppress_request_event() RETURNS trigger LANGUAGE plpgsql AS \$fixture\$
BEGIN RETURN NULL; END;
\$fixture\$;
CREATE TRIGGER fixture_broken_failure_event BEFORE INSERT ON writ_ledger.failure_record
FOR EACH ROW WHEN (NEW.code = 'SUPPRESSED') EXECUTE FUNCTION writ_ledger.fixture_suppress_request_event();
CREATE TRIGGER fixture_broken_request_event BEFORE INSERT ON writ_ledger.approval_request_event
FOR EACH ROW WHEN (NEW.request_id = 'broken-event') EXECUTE FUNCTION writ_ledger.fixture_suppress_request_event();
INSERT INTO writ_ledger.scope_role VALUES ('integration', 'worker', 'fixture_worker');
INSERT INTO writ_migration.writer_admission (tenant, project, source_digest, staged_digest, epoch, admitted_epoch)
SELECT tenant, project, repeat('a', 64), repeat('b', 64), 1, admitted_epoch
FROM (VALUES ('enterprise', 'active', 1), ('enterprise', 'other', 1), ('enterprise', 'denied', 1), ('enterprise', 'race', 1),
             ('enterprise', 'failure', 1), ('enterprise', 'legacy-guard', 1), ('enterprise', 'unadmitted', NULL),
             ('miscount', 'active', 1), ('invalid-permit', 'active', 1)) AS seeds(tenant, project, admitted_epoch);
INSERT INTO writ_ledger.tenant_quota (tenant, quota_limit, outstanding)
VALUES ('enterprise', 8, 0), ('miscount', 8, 1), ('invalid-permit', 8, 0);
-- Four real dispatches below advance the allocator to the persisted takeover fixture (15002).
UPDATE writ_ledger.permit_allocator SET next_permit = 14998;
INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status, permit)
VALUES ('enterprise', 'active', 'reserved', 'sha256:' || repeat('a', 64), 'reserved', NULL),
       ('enterprise', 'active', 'dispatched', 'sha256:' || repeat('b', 64), 'dispatched', 10),
       ('enterprise', 'other', 'legacy-unknown', 'sha256:' || repeat('c', 64), 'unknown_reconcile', NULL),
       ('enterprise', 'other', 'observed', 'sha256:' || repeat('d', 64), 'observed_success', 12);
INSERT INTO writ_ledger.scope_role VALUES ('enterprise', 'other', 'fixture_worker');
GRANT EXECUTE ON FUNCTION writ_ledger.read_execution_receipt(text,text,text,text,bigint,text,text)
    TO fixture_worker;
INSERT INTO writ_ledger.takeover_role
SELECT tenant, project, 'fixture_takeover' FROM writ_migration.writer_admission
WHERE tenant = 'miscount' OR
      (tenant = 'enterprise' AND project IN ('active', 'other', 'race', 'failure', 'legacy-guard', 'unadmitted'));
GRANT USAGE ON SCHEMA writ_ledger TO fixture_takeover;
INSERT INTO writ_migration.writer_admission (tenant,project,source_digest,staged_digest,epoch,admitted_epoch)
VALUES ('integration','key-custodian',repeat('a',64),repeat('b',64),1,1),
       ('integration','key-consumer',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES
    ('integration','key-custodian','fixture_worker'), ('integration','key-consumer','fixture_takeover');
GRANT EXECUTE ON FUNCTION writ_ledger.key_revoked(text,text,text,text,bigint,text,text),
    writ_ledger.read_floor(text,text,text,text,bigint) TO fixture_worker,fixture_takeover;
INSERT INTO writ_migration.writer_admission VALUES
    ('fixture-tenant','fixture-project',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES ('fixture-tenant','fixture-project','fixture_worker'),
    ('fixture-tenant','fixture-project','fixture_takeover'), ('fixture-tenant','fixture-project','fixture_migrator');
GRANT USAGE ON SCHEMA writ_ledger TO fixture_m4,fixture_migrator;
INSERT INTO writ_ledger.scope_role VALUES ('fixture-tenant','fixture-project','fixture_m4');
INSERT INTO writ_ledger.m4_profile VALUES ('fixture-tenant','fixture-project','fixture_m4','localhost',
    'http://localhost:8443','approval-listener','writ-host-adapter:fixture');
INSERT INTO writ_ledger.m4_human VALUES ('fixture-tenant','fixture-project','writ-local','alice',
    '2026-11-01T00:00:00Z','writ-local','admin',ARRAY[]::text[],ARRAY[]::text[],false);
INSERT INTO writ_ledger.m4_passkey VALUES ('fixture-tenant','fixture-project','writ-local','alice',
    'cred-alice','fixture-credential',false);
INSERT INTO writ_ledger.m4_passkey VALUES ('fixture-tenant','fixture-project','writ-local','alice',
    'cred-spare','second-fixture-credential',false);
INSERT INTO writ_ledger.m4_approver_role VALUES ('fixture-tenant','fixture-project','writ-local','alice',
    'fixture-role','2026-11-01T00:00:00Z',false);
INSERT INTO writ_ledger.m4_approver_role VALUES ('fixture-tenant','fixture-project','writ-local','alice',
     'fixture-revoker','2026-11-01T00:00:00Z',false,'revoker',true);
INSERT INTO writ_ledger.m4_human VALUES ('fixture-tenant','fixture-project','writ-local','project-revoker',
    '2026-11-01T00:00:00Z','writ-local','admin',ARRAY[]::text[],ARRAY[]::text[],false);
INSERT INTO writ_ledger.m4_passkey VALUES ('fixture-tenant','fixture-project','writ-local','project-revoker',
    'local-revoker-key','fixture-credential',false);
INSERT INTO writ_ledger.m4_approver_role VALUES ('fixture-tenant','fixture-project','writ-local','project-revoker',
    'project-revoker-role','2026-11-01T00:00:00Z',false,'revoker',false);

-- The same human legitimately holds a separate scoped enrollment and passkey.
INSERT INTO writ_migration.writer_admission VALUES('fixture-tenant','identity-peer',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES ('fixture-tenant','identity-peer','fixture_m4');
INSERT INTO writ_ledger.m4_profile VALUES ('fixture-tenant','identity-peer','fixture_m4','localhost',
    'http://localhost:8443','approval-listener','writ-host-adapter:fixture');
INSERT INTO writ_ledger.m4_human VALUES ('fixture-tenant','identity-peer','writ-local','alice',
    '2026-11-01T00:00:00Z','writ-local','admin',ARRAY[]::text[],ARRAY[]::text[],false);
INSERT INTO writ_ledger.m4_approver_role VALUES ('fixture-tenant','identity-peer','writ-local','alice',
    'peer-approver','2026-11-01T00:00:00Z',false);
INSERT INTO writ_ledger.m4_passkey VALUES ('fixture-tenant','identity-peer','writ-local','alice',
    'peer-alice-key','other-fixture-credential',false);
GRANT EXECUTE ON FUNCTION
    writ_ledger.m4_credential_lengths(text,text,text,text,bigint,text,text,text),
    writ_ledger.m4_inbox_ids(text,text,text,text,bigint,text),
    writ_ledger.m4_read_actor(text,text,text,text,bigint,text,text),
    writ_ledger.m4_login_issue(text,text,text,text,bigint,text,text,text,text,text[],bytea,text,text,text),
    writ_ledger.m4_login_row(text,text,text,text,bigint,text),
    writ_ledger.m4_login_refuse(text,text,text,text,bigint,text,text,text),
    writ_ledger.m4_login_commit(text,text,text,text,bigint,text,text,text,text,bytea),
    writ_ledger.m4_context(text,text,text,text,bigint,text),
    writ_ledger.m4_actor(text,text,text,text,bigint,text,text),
    writ_ledger.m4_issue(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text[],bytea,text,text,text),
    writ_ledger.m4_read_challenge(text,text,text,text,bigint,text),
    writ_ledger.m4_refuse(text,text,text,text,bigint,text,text,text),
    writ_ledger.m4_commit(text,text,text,text,bigint,text,text,text,text,text,bytea),
    writ_ledger.m4_permission_actor(text,text,text,text,bigint,text,text,text),
    writ_ledger.session_prefix(text,text,text,text,bigint),
    writ_ledger.session_signing_key(text,text,text,text,bigint,text,text),
    writ_ledger.signoff_context(text,text,text,text,bigint,text),
    writ_ledger.signoff_issue(text,text,text,text,bigint,text,text,text,text,text,text,text,text[],bytea,text,text),
    writ_ledger.signoff_read(text,text,text,text,bigint,text),writ_ledger.signoff_refuse(text,text,text,text,bigint,text,text,text),
    writ_ledger.signoff_commit(text,text,text,text,bigint,text,text,text,text,bytea),
    writ_ledger.m4_revoke_target(text,text,text,text,bigint,text,text,text),
    writ_ledger.m4_revoke_issue(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text[],bytea,text,text,text),
    writ_ledger.m4_revoke_read(text,text,text,text,bigint,text),
    writ_ledger.m4_revoke_refuse(text,text,text,text,bigint,text,text,text),
    writ_ledger.m4_revoke_commit(text,text,text,text,bigint,text,text,text,text,bytea)
    TO fixture_m4;
SET SESSION AUTHORIZATION fixture_m4;
SELECT 1/(CASE WHEN count(*)=1 THEN 1 ELSE 0 END)
FROM writ_ledger.m4_actor('fixture-tenant','identity-peer',repeat('a',64),repeat('b',64),1,'writ-local','alice');
RESET SESSION AUTHORIZATION;
GRANT EXECUTE ON FUNCTION writ_ledger.use_m4_grant(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text,text,bigint),
    writ_ledger.use_m4_grant(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text,text)
    TO fixture_worker;

GRANT EXECUTE ON FUNCTION writ_ledger.read_floor(text,text,text,text,bigint),
    writ_ledger.raise_floor(text,text,text,text,bigint,bigint,integer),
    writ_ledger.append_audit(text,text,text,text,bigint,text,text,text,text,text,text) TO fixture_migrator,fixture_m4,fixture_takeover;
INSERT INTO writ_ledger.scope_role VALUES ('fixture-tenant','fixture-project','fixture_observer');
INSERT INTO writ_ledger.takeover_sink VALUES ('fixture-tenant','fixture-project','independent-test-sink','fixture_observer');
GRANT EXECUTE ON FUNCTION writ_ledger.dispatch_sealed_allow(text,text,text,text,bigint,text,text,text,text,text,bigint) TO fixture_worker;
INSERT INTO writ_migration.writer_admission VALUES ('integration','identity-driver',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES ('integration','identity-driver','fixture_takeover'),
    ('integration','identity-driver','fixture_observer'),('integration','identity-driver','fixture_worker');
INSERT INTO writ_ledger.enterprise_identity_profile VALUES ('integration','identity-driver','https://id.invalid',
    'enterprise-test','fixture_observer','fixture_takeover','step-up',ARRAY['mfa'],90);
GRANT EXECUTE ON FUNCTION writ_ledger.enterprise_enroll(text,text,text,text,bigint,uuid,text,text,text,boolean),
 writ_ledger.enterprise_link_enrollment(text,text,text,text,bigint,uuid,jsonb) TO fixture_takeover;
GRANT EXECUTE ON FUNCTION writ_ledger.read_floor(text,text,text,text,bigint),
 writ_ledger.begin_enterprise_review(text,text,text,text,bigint,uuid,uuid,text,text,text),
 writ_ledger.read_enterprise_review(text,text,text,text,bigint,uuid,text),
 writ_ledger.verify_enterprise_challenge(text,text,text,text,bigint,uuid,uuid,text,text,text,text,text,text[],bigint,bigint,text)
 TO fixture_observer;
INSERT INTO writ_ledger.authorization_custodian VALUES ('fixture-tenant','fixture-project','fixture_takeover');
GRANT EXECUTE ON FUNCTION writ_ledger.bind_workflow_protection(text,text,text,text,bigint,bigint,text,text[],text),
    writ_ledger.publish_authorization(text,text,text,text,bigint,bigint,text) TO fixture_takeover;
GRANT EXECUTE ON FUNCTION writ_ledger.read_promoted_workflow(text,text,text,text,bigint,text),
    writ_ledger.read_workflow(text,text,text,text,bigint,text),
    writ_ledger.reserve_sealed_allow(text,text,text,text,bigint,text,text,text,text,text,bigint) TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_ledger.record_session_approval(text,text,text,text,bigint,text,text,text,text,text,text) TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_ledger.session_approval_context(text,text,text,text,bigint,text,text,text),
    writ_ledger.session_approval_display(text,text,text,text,bigint,text) TO fixture_m4;
GRANT EXECUTE ON FUNCTION writ_ledger.session_prefix(text,text,text,text,bigint),
    writ_ledger.session_signing_key(text,text,text,text,bigint,text,text),
    writ_ledger.read_sealed_receipt(text,text,text,text,bigint,text,text,text,text,text),
    writ_ledger.append_session_head(text,text,text,text,bigint,text,text,text,text,text) TO fixture_takeover;
GRANT EXECUTE ON FUNCTION writ_ledger.read_promotion_receipt(text,text,text,text,bigint,text),
    writ_ledger.promotion_key_current(text,text,text,text,bigint,text,text),
    writ_ledger.record_signoff_source(text,text,text,text,bigint,text,text,text,text,text,text,text,bigint,text,text,text,text,text,text,text,text,text),
    writ_ledger.signoff_sources_fresh(text,text,text,text,bigint,text[],text),
    writ_ledger.signoff_context(text,text,text,text,bigint,text),writ_ledger.promotion_signoff(text,text,text,text,bigint,text),
    writ_ledger.promotion_inputs(text,text,text,text,bigint,text,text[],text[]),
    writ_ledger.session_prefix(text,text,text,text,bigint),
    writ_ledger.session_signing_key(text,text,text,text,bigint,text,text),
    writ_ledger.commit_protected_promotion(text,text,text,text,bigint,text,text,text,text,text,text[],text,text,text,text,text),
    writ_ledger.commit_ordinary_transition(text,text,text,text,bigint,text,text,text,text,text,text,text,text) TO fixture_worker;
SELECT 1 / (CASE WHEN
    NOT has_function_privilege('fixture_m4','writ_ledger.read_sealed_receipt(text,text,text,text,bigint,text,text,text,text,text)','EXECUTE')
    AND NOT has_function_privilege('fixture_m4','writ_ledger.append_session_head(text,text,text,text,bigint,text,text,text,text,text)','EXECUTE')
    AND NOT has_function_privilege('fixture_worker','writ_ledger.m4_commit(text,text,text,text,bigint,text,text,text,text,text,bytea)','EXECUTE')
    THEN 1 ELSE 0 END);
GRANT EXECUTE ON FUNCTION writ_ledger.publish_evaluator(text,text,text,text,bigint,bigint,text,text,text,text,text,text,text),
    writ_ledger.read_evaluator_publication(text,text,text,text,bigint,text) TO fixture_takeover;
INSERT INTO writ_ledger.workflow_custodian VALUES ('fixture-tenant','fixture-project','fixture_takeover');
GRANT EXECUTE ON FUNCTION writ_ledger.administer_workflow(text,text,text,text,bigint,text,text,text,text,text,text,text,text,text,text,text),
    writ_ledger.read_promoted_workflow(text,text,text,text,bigint,text),
    writ_ledger.read_workflow(text,text,text,text,bigint,text) TO fixture_takeover;
INSERT INTO writ_migration.writer_admission VALUES ('integration','acceptance-test',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES
    ('integration','acceptance-test','fixture_worker'), ('integration','acceptance-test','fixture_takeover');
INSERT INTO writ_ledger.acceptance_policy_custodian VALUES
    ('fixture-tenant','fixture-project','fixture_migrator'), ('integration','acceptance-test','fixture_worker');
INSERT INTO writ_ledger.tenant_quota VALUES ('fixture-tenant',4,0);
INSERT INTO writ_ledger.execution_receipt(tenant,project,idempotency_key,fingerprint,status)
VALUES ('fixture-tenant','fixture-project','historic-no-event','sha256:ed89f546e840d8016cab22e0da55a6b0738058f6516e088206f9c6fac9776ccc','reserved');
-- D-012 fingerprint of the M0 golden base_request read by the broker test.
INSERT INTO writ_ledger.execution_receipt (tenant,project,idempotency_key,fingerprint,status,permit)
VALUES ('fixture-tenant','fixture-project','idem-1',
        'sha256:887e121280c452dfb4ffb5387d03681562f929bd84cb824bac9ca474c4509c3e','observed_success',20);
GRANT EXECUTE ON FUNCTION writ_ledger.publish_acceptance_policy(text,text,text,text,bigint,bigint,text,text,text,text,text,text,text),
    writ_ledger.read_acceptance_prerequisites(text,text,text,text,bigint,text) TO fixture_worker, fixture_takeover, fixture_migrator;
GRANT EXECUTE ON FUNCTION writ_ledger.read_sealed_receipt(text,text,text,text,bigint,text,text,text,text,text)
    TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_ledger.admit_key(text,text,text,text,bigint,text,text,text),
    writ_ledger.revoke_key(text,text,text,text,bigint,text,text,text,text,text,text) TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_ledger.advance_accounted_fence(text,text,text,text,bigint,uuid),
    writ_ledger.read_accounted_fence(text,text,text,text,bigint,bigint,uuid) TO fixture_takeover;
CREATE FUNCTION writ_migration.fixture_suppress_allow_event() RETURNS trigger LANGUAGE plpgsql AS \$fixture\$
BEGIN
    RETURN NULL;
END;
\$fixture\$;
CREATE TRIGGER fixture_suppress_allow_event BEFORE INSERT ON writ_ledger.allow_reservation_event
FOR EACH ROW WHEN (NEW.idempotency_key = 'failed-event') EXECUTE FUNCTION writ_migration.fixture_suppress_allow_event();
CREATE FUNCTION writ_migration.fixture_fail_receipt() RETURNS trigger LANGUAGE plpgsql AS \$fixture\$
BEGIN
    IF NEW.project = TG_ARGV[0] AND NEW.operation_id = '093fd24a-7c43-404d-884c-067a818e2bb4' THEN
        RAISE EXCEPTION 'fixture failure after the ownership update';
    END IF;
    RETURN NEW;
END;
\$fixture\$;
CREATE TRIGGER fixture_release_rollback AFTER INSERT ON writ_migration.fence_receipt
FOR EACH ROW EXECUTE FUNCTION writ_migration.fixture_fail_receipt('rollback');
CREATE CONSTRAINT TRIGGER fixture_commit_rollback AFTER INSERT ON writ_migration.fence_receipt
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION writ_migration.fixture_fail_receipt('commit-failure');
CREATE CONSTRAINT TRIGGER fixture_account_rollback AFTER INSERT ON writ_migration.fence_receipt
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION writ_migration.fixture_fail_receipt('failure');
CREATE FUNCTION writ_migration.fixture_empty_admission() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS \$fixture\$
BEGIN
    INSERT INTO writ_ledger.audit_event (tenant, project, epoch, event_class, code)
    VALUES (NEW.tenant, NEW.project, NEW.epoch, 'refusal', 'UNEXPECTED_COMMIT');
    RETURN NULL;
END;
\$fixture\$;
CREATE TRIGGER fixture_empty_admission BEFORE UPDATE ON writ_migration.writer_admission
FOR EACH ROW WHEN (NEW.project = 'no-admission')
EXECUTE FUNCTION writ_migration.fixture_empty_admission();
REVOKE ALL ON FUNCTION writ_migration.fixture_empty_admission() FROM PUBLIC;
DO \$fixture\$
BEGIN
    PERFORM writ_migration.advance_fence('enterprise', 'other', repeat('a', 64), repeat('b', 64), 1);
    SET CONSTRAINTS writ_migration.require_accounted_takeover IMMEDIATE;
    RAISE EXCEPTION 'unaccounted enterprise advance was allowed';
EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'enterprise takeover requires an accounting receipt' THEN
        RAISE;
    END IF;
END;
\$fixture\$;
SQL

owner_sql <<'SQL'
BEGIN;
INSERT INTO writ_ledger.scope_role VALUES ('integration','approval',session_user::regrole);
DO $$
BEGIN
    PERFORM writ_ledger.append_audit('integration','approval',repeat('a',64),repeat('b',64),1,
                                    'approval','request_created',NULL,NULL,NULL,NULL);
    RAISE EXCEPTION 'direct audit manufactured an approval event';
EXCEPTION WHEN check_violation THEN NULL;
END;
$$;
ROLLBACK;
SQL

(
    export PATH="$pgbin:$PATH" PGHOST="$fixture/socket" PGPORT="$port" PGUSER=fixture_owner PGDATABASE=postgres
    python3 -B "$project/test_key_order.py"
    python3 -B "$project/test_policy_order.py"
)
# Only the configured M4 process can use the ceremony routines, and even
# that login has no direct write privileges on the underlying authority rows.
test "$(owner_sql -Atc "
    SELECT NOT EXISTS (
        SELECT FROM pg_proc p CROSS JOIN (VALUES ('fixture_worker'),('fixture_migrator'),
            ('fixture_observer'),('fixture_takeover'),('fixture_readonly')) AS ordinary(login)
        WHERE p.pronamespace='writ_ledger'::regnamespace AND left(p.proname,3)='m4_'
            AND has_function_privilege(login,p.oid,'EXECUTE'))
    AND NOT EXISTS (
        SELECT FROM pg_class c CROSS JOIN (VALUES ('fixture_worker'),('fixture_m4'),
            ('fixture_migrator'),('fixture_observer'),('fixture_takeover'),('fixture_readonly')) AS client(login)
        WHERE c.relnamespace='writ_ledger'::regnamespace AND c.relkind='r' AND left(c.relname,3)='m4_'
            AND has_table_privilege(login,c.oid,'INSERT,UPDATE,DELETE'))")" = t
owner_sql -f "$project/test_ordinary_approval_context.sql" -f "$project/test_approval_expiry.sql" -f "$project/test_enterprise_identity.sql" -f "$project/test_sink_takeover.sql"
(
    export PATH="$pgbin:$PATH" PGHOST="$fixture/socket" PGPORT="$port" PGUSER=fixture_owner PGDATABASE=postgres
    python3 -B "$project/test_sink_properties.py"
)
owner_sql -c 'CREATE DATABASE fixture_effect'
owner_sql -c 'GRANT EXECUTE ON FUNCTION writ_ledger.dispatch_for_sink(text,text,text,text,bigint,text,text,text) TO fixture_observer'
effect_sql() {
    pg psql -X -v ON_ERROR_STOP=1 -h "$fixture/socket" -p "$port" -U fixture_owner fixture_effect "$@"
}
effect_sql -f "$schema/effect_sink.sql"
effect_sql <<'SQL'
REVOKE CONNECT ON DATABASE fixture_effect FROM PUBLIC;
GRANT CONNECT ON DATABASE fixture_effect TO fixture_observer,fixture_worker;
GRANT USAGE ON SCHEMA writ_effect_sink TO fixture_observer,fixture_worker;
GRANT EXECUTE ON FUNCTION writ_effect_sink.read_outcome(text,text,text,text,bigint,text,bigint),
    writ_effect_sink.claim_bound(text,text,text,text,bigint,bigint,text,text,text),
    writ_effect_sink.settle(text,text,text,text,bigint,bigint,text,text,text) TO fixture_worker;
CREATE SCHEMA writ_effect_target;
CREATE TABLE writ_effect_target.changed(permit bigint PRIMARY KEY, request jsonb NOT NULL);
CREATE FUNCTION writ_effect_target.apply(num bigint, value jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO writ_effect_target.changed VALUES (num,value);
    RETURN value->>'idempotency_key' IN ('quota-three','m4-approved');
END;
$$;
REVOKE ALL ON FUNCTION writ_effect_target.apply(bigint,jsonb) FROM PUBLIC;
GRANT USAGE ON SCHEMA writ_effect_target TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_effect_target.apply(bigint,jsonb) TO fixture_worker;
GRANT EXECUTE ON FUNCTION writ_effect_sink.register_bound_dispatch(text,text,text,text,bigint,bigint,text,text,text)
 TO fixture_observer;
INSERT INTO writ_effect_sink.epoch_adapter VALUES ('fixture-tenant','fixture-project',1,'fixture_worker');
INSERT INTO writ_effect_sink.scope VALUES ('fixture-tenant','fixture-project','independent-test-sink',repeat('a',64),repeat('b',64),
    1,true,'fixture_worker','fixture_takeover','fixture_observer');
SQL
export WRIT_M10_TEST_OWNER_SOCKET="$fixture/socket" WRIT_M10_TEST_PORT="$port"
export WRIT_M10_TEST_POSTGRES_CA="$fixture/ca.pem"
export WRIT_M10_TEST_POSTGRES_WRONG_CA="$fixture/wrong-ca.pem"
export WRIT_M10_TEST_POSTGRES_DSN="host=localhost port=$port dbname=postgres user=fixture_migrator password=$migrator_password"
export WRIT_M10_TEST_POSTGRES_M4_DSN="host=localhost port=$port dbname=postgres user=fixture_m4 password=$m4_password"
export WRIT_M10_TEST_POSTGRES_WORKER_DSN="host=localhost port=$port dbname=postgres user=fixture_worker password=$worker_password"
export WRIT_M10_TEST_POSTGRES_TAKEOVER_DSN="host=localhost port=$port dbname=postgres user=fixture_takeover password=$takeover_password"
export WRIT_M10_TEST_POSTGRES_OBSERVER_DSN="host=localhost port=$port dbname=postgres user=fixture_observer password=$observer_password"
export WRIT_M10_TEST_POSTGRES_READONLY_DSN="host=localhost port=$port dbname=postgres user=fixture_readonly password=$readonly_password"
if [ -n "${WRIT_M10_TEST_APPROVAL_LISTENER:-}" ] || [ -n "${WRIT_M10_TEST_CHROMIUM:-}" ]; then
    PATH="$pgbin:$PATH" python3 -B "$project/../approval-listener/tests/browser.py" \
        "${WRIT_M10_TEST_APPROVAL_LISTENER:?missing built listener}" "${WRIT_M10_TEST_CHROMIUM:?missing Chromium executable}"
fi
owner_sql <<'SQL'
INSERT INTO writ_migration.writer_admission VALUES ('observe-contest','project',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES ('observe-contest','project','fixture_observer'::regrole);
INSERT INTO writ_ledger.tenant_quota VALUES ('observe-contest',1,0);
INSERT INTO writ_ledger.execution_receipt (tenant,project,idempotency_key,fingerprint,status,permit)
-- Observer permits stay outside the takeover workload's 9001..14000 range.
VALUES ('observe-contest','project','item','sha256:' || repeat('e',64),'dispatched',8787);
INSERT INTO writ_migration.writer_admission VALUES ('reconcile-race','project',repeat('a',64),repeat('b',64),1,1);
INSERT INTO writ_ledger.scope_role VALUES ('reconcile-race','project','fixture_observer'::regrole);
INSERT INTO writ_ledger.tenant_quota VALUES ('reconcile-race',2,0);
INSERT INTO writ_ledger.execution_receipt (tenant,project,idempotency_key,fingerprint,status,permit)
VALUES ('reconcile-race','project','first','sha256:' || repeat('a',64),'dispatched',8781),
       ('reconcile-race','project','later','sha256:' || repeat('b',64),'reserved',NULL);
SQL
observer_case() (
    export PATH="$pgbin:$PATH" PGHOST=localhost PGPORT="$port" PGUSER=fixture_observer PGDATABASE=postgres
    export PGSSLMODE=verify-full PGSSLROOTCERT="$fixture/ca.pem" PGPASSWORD="$observer_password"
    python3 -B "$project/$1" "$2"
)
observer_case test_observer_permit.py race
observer_case test_reconciliation_scan.py scan
# The competing lifecycle transaction commits between the independent scan and
# resolution. Its receipt must remain eligible for its own terminal observation.
owner_sql -c "UPDATE writ_ledger.execution_receipt SET status='dispatched', permit=8782
    WHERE tenant='reconcile-race' AND idempotency_key='later';"
observer_case test_reconciliation_scan.py stale
cargo test --locked --manifest-path "$project/Cargo.toml" --test migration_live -- \
    --ignored --nocapture --skip restarted_server_retains_the_fence_audit_and_exact_time_floor \
    --skip live_admission_replay_contention_measurement
owner_sql <<'SQL'
DO $$
BEGIN
    -- A second purpose may not reuse the same verifier state, even with a fresh ID.
    BEGIN
        INSERT INTO writ_ledger.m4_read_login(id,tenant,project,epoch,issuer,subject,page,idem,rp_id,origin,channel,allowed,state,digest,issued,expires)
            SELECT 'cross-purpose-copy',tenant,project,issued_epoch,issuer,subject,'page','login',rp_id,origin,channel,
                allowed,state,state_digest,issued_at,expires_at FROM writ_ledger.m4_challenge LIMIT 1;
        RAISE EXCEPTION 'reused verifier state accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    IF (SELECT count(*) FROM writ_ledger.m4_identity_withdrawal) <> 3 OR NOT EXISTS (
        SELECT FROM writ_ledger.m4_human WHERE tenant='fixture-tenant' AND project='identity-peer' AND subject='alice' AND NOT withdrawn
    ) THEN RAISE EXCEPTION 'M4 global withdrawal provenance missing'; END IF;
    IF (SELECT count(*) FROM writ_ledger.m4_revocation r JOIN writ_ledger.audit_event a
        ON (r.audit_seq,r.tenant,r.project,r.id)=(a.sequence,a.tenant,a.project,a.operator_id)
        WHERE (r.tenant,r.project,r.status,a.event_class,a.code) =
            ('fixture-tenant','fixture-project','consumed','approval','revoked')) <> 4
       OR NOT EXISTS (SELECT FROM writ_ledger.m4_revocation WHERE kind='grant' AND use_state='after_dispatch') THEN
        RAISE EXCEPTION 'M4 revocation sequence or dispatch disposition missing';
    END IF;
    BEGIN
        UPDATE writ_ledger.m4_approver_role SET withdrawn=false WHERE assignment='fixture-role' AND withdrawn;
        RAISE EXCEPTION 'role reactivated' USING ERRCODE='XX000';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'M4 history is permanent' THEN RAISE; END IF;
    END;
    BEGIN
        DELETE FROM writ_ledger.m4_revocation WHERE status='consumed';
        RAISE EXCEPTION 'revocation evidence deleted' USING ERRCODE='XX000';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'M4 history is permanent' THEN RAISE; END IF;
    END;
END $$;
SET SESSION AUTHORIZATION fixture_m4;
DO $$
BEGIN
    IF EXISTS (SELECT FROM writ_ledger.m4_actor('fixture-tenant','identity-peer',repeat('a',64),repeat('b',64),
        1,'writ-local','alice')) THEN RAISE EXCEPTION 'global withdrawal missed another project'; END IF;
END $$;
RESET SESSION AUTHORIZATION;
SQL
if [ "${WRIT_M10_TEST_BENCHMARK:-1}" != 0 ]; then
    cargo test --locked --manifest-path "$project/Cargo.toml" --test migration_live -- \
        --ignored --nocapture live_admission_replay_contention_measurement
fi

cargo test --locked --manifest-path "$project/Cargo.toml" --test takeover_live -- \
    --ignored --nocapture --skip accounted_receipt_survives_server_restart \
    --skip live_accounted_takeover_measurement --skip refuses_invalid_global_permit

owner_sql <<'SQL'
INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status, permit)
VALUES ('invalid-permit', 'active', 'observed', 'sha256:' || repeat('f', 64), 'observed_success', 15002);
SQL
cargo test --locked --manifest-path "$project/Cargo.toml" --test takeover_live -- \
    --ignored --nocapture --exact refuses_invalid_global_permit
owner_sql -c "DELETE FROM writ_ledger.execution_receipt WHERE tenant = 'invalid-permit';"

if [ "${WRIT_M10_TEST_BENCHMARK:-1}" != 0 ]; then
    owner_sql <<'SQL'
INSERT INTO writ_migration.writer_admission (tenant, project, source_digest, staged_digest, epoch, admitted_epoch)
SELECT 'benchmark', 'project-' || p, repeat('a', 64), repeat('b', 64), 1, 1
FROM generate_series(0, 7) AS p;
INSERT INTO writ_ledger.tenant_quota VALUES ('benchmark', 6000, 0);
INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status, permit)
SELECT 'benchmark', 'project-' || (n % 8), 'receipt-' || n, 'sha256:' || repeat('c', 64),
    (ARRAY['reserved', 'dispatched', 'observed_success', 'observed_failure'])[1 + (n % 4)],
    CASE WHEN n % 4 <> 0 THEN 9000 + n END
FROM generate_series(1, 5000) AS n;
INSERT INTO writ_ledger.takeover_role
SELECT tenant, project, 'fixture_takeover' FROM writ_migration.writer_admission WHERE tenant = 'benchmark';
ANALYZE writ_ledger.execution_receipt;
SQL
    cargo test --locked --manifest-path "$project/Cargo.toml" --test takeover_live -- \
        --ignored --nocapture live_accounted_takeover_measurement
fi

pg pg_ctl -D "$fixture/data" -m fast -w restart -l "$fixture/server.log"
observer_case test_observer_permit.py restart
observer_case test_reconciliation_scan.py restart
test "$(owner_sql -Atc "SELECT q.outstanding=1 AND
    (SELECT count(*) FROM writ_ledger.reconciliation_event WHERE tenant=q.tenant)=1 AND
    (SELECT permit=8781 AND status='unknown_reconcile' AND evidence='none' FROM writ_ledger.reconciliation_event WHERE tenant=q.tenant) AND
    (SELECT permit=8782 AND status='observed_success' FROM writ_ledger.observation_event WHERE tenant=q.tenant)
    FROM writ_ledger.tenant_quota q WHERE tenant='reconcile-race'")" = t
test "$(owner_sql -Atc "SELECT (r.status=e.status AND r.permit=8787 AND e.permit=r.permit AND q.outstanding=0)
  FROM writ_ledger.execution_receipt r JOIN writ_ledger.observation_event e USING (tenant,idempotency_key)
  JOIN writ_ledger.tenant_quota q USING (tenant) WHERE r.tenant='observe-contest' AND r.idempotency_key='item'")" = t
server_pid=$(head -n 1 "$fixture/data/postmaster.pid")
if [ -r "/proc/$server_pid/status" ]; then
    awk '/^VmRSS:/ {print "restarted postmaster RSS (excludes backends):", $2, $3}' "/proc/$server_pid/status"
fi
du -sk "$fixture/data"
cargo test --locked --manifest-path "$project/Cargo.toml" --test migration_live -- \
    --ignored --nocapture restarted_server_retains_the_fence_audit_and_exact_time_floor
cargo test --locked --manifest-path "$project/Cargo.toml" --test takeover_live -- \
    --ignored --nocapture accounted_receipt_survives_server_restart
audit=$(owner_sql -Atc "
    SELECT epoch, event_class, code
    FROM writ_ledger.audit_event WHERE tenant = 'integration' AND project = 'worker'
    ORDER BY sequence")
test "$audit" = '1|refusal|TEST_FIRST_OWNER
1|clock|startup
2|refusal|TEST_SUCCESSOR'

test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.audit_event WHERE code = 'UNEXPECTED_COMMIT'")" = 0

test "$(owner_sql -Atc "
    SELECT count(*) FROM writ_ledger.approval_request r
    JOIN writ_ledger.approval_request_event e USING (request_id)
    JOIN writ_ledger.audit_event a ON a.sequence = e.audit_seq
    WHERE r.request_id = 'pending' AND r.context::jsonb->>'canonical_resource_id' = 'original'
      AND r.status = 'expired' AND a.epoch = 1 AND a.event_class = 'approval' AND a.code = 'request_created'
      AND a.tenant = r.tenant AND a.project = r.project AND a.effective = r.created_at
      AND e.request_fingerprint = 'request-fingerprint' AND e.policy_bundle_sha = 'policy'
      AND e.provenance_version = 'writ-provenance-2'")" = 1
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.audit_event WHERE event_class = 'approval' AND code='request_created' AND tenant='integration'")" = 3
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.approval_expiry_event e
    JOIN writ_ledger.approval_request r USING(request_id) JOIN writ_ledger.audit_event a ON a.sequence=e.audit_seq
    WHERE r.status='expired' AND r.request_id IN ('pending','approval-race') AND a.epoch=1 AND a.code='expired'
      AND a.tenant=r.tenant AND a.project=r.project AND a.effective=r.expires_at AND e.floor_ns=1")" = 2
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.approval_request WHERE request_id IN ('broken-event','wrong')")" = 0

test "$(owner_sql -Atc "
    SELECT a.epoch, a.code, f.transaction_name, f.stage, f.category, f.code,
           f.progress, f.possible_progress, f.outcome_unknown
    FROM writ_ledger.audit_event a LEFT JOIN writ_ledger.failure_record f ON f.audit_seq = a.sequence
    WHERE a.tenant = 'integration' AND a.project = 'failure-audit'")" = \
'1|LEDGER_UNAVAILABLE|adapter|effect|effect|TRANSPORT|dispatched_without_effect|dispatched_with_effect|t'

test "$(owner_sql -Atc "
    SELECT count(*) FROM writ_ledger.key_revocation
    WHERE tenant='integration' AND project='key-custodian' AND epoch=1
      AND recorded_by='fixture_worker' AND scope='key_id' AND reason='original'
      AND key_id='ingress/alpha' AND purpose='ingress'")" = 1
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.key_revocation")" = 4

# Inspect the exact fresh reservation after restart, including the separately
# authorized replay. No attempted insert survived a suppressed creation event.
test "$(owner_sql -Atc "SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant='fixture-tenant'")" = 4
test "$(owner_sql -Atc "SELECT authorization_revision,acceptance_revision,epoch,recorded_by
  FROM writ_ledger.allow_reservation_event WHERE tenant='fixture-tenant' AND idempotency_key='new-receipt'
  ORDER BY authorization_revision")" = '1|2|1|fixture_worker
3|2|1|fixture_worker'
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.execution_receipt WHERE tenant='fixture-tenant'
  AND idempotency_key IN ('failed-event','quota-full','requires-stored-revision','requires-a-grant')")" = 0
test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.allow_reservation_event WHERE idempotency_key='historic-no-event'")" = 0
test "$(effect_sql -Atc "SELECT array_agg(idempotency_key ORDER BY idempotency_key)=ARRAY['declined-target','m4-approved','quota-three','quota-two'] FROM writ_effect_sink.dispatch_binding
 WHERE tenant='fixture-tenant' AND project='fixture-project' AND epoch=1")" = t
test "$(effect_sql -Atc "SELECT count(*) FROM writ_effect_target.changed t JOIN writ_effect_sink.permit p USING(permit)
  WHERE p.tenant='fixture-tenant' AND p.idempotency_key='quota-three' AND t.request->>'idempotency_key'=p.idempotency_key
   AND p.outcome='applied'")" = 1
test "$(effect_sql -Atc "SELECT count(*) FROM writ_effect_sink.permit p WHERE p.idempotency_key='declined-target'
 AND p.outcome='failed' AND NOT EXISTS (SELECT FROM writ_effect_target.changed t WHERE t.permit=p.permit)")" = 1

PATH="$pgbin:$PATH" PGHOST="$fixture/socket" PGPORT="$port" PGDATABASE=postgres python3 -B "$project/test_security_owner_audit.py"

# Exercise a separate scoped workflow after checking the fixed permit inventory.
(
    export PATH="$pgbin:$PATH" PGHOST="$fixture/socket" PGPORT="$port" PGUSER=fixture_owner PGDATABASE=postgres
    python3 -B "$project/test_workflow_authority.py"
    python3 -B "$project/tests/protected_promotion.py"
)
PGPASSWORD="$worker_password" python3 -B "$project/tests/physical_failover.py" "$fixture" "$pgbin" "$port"
