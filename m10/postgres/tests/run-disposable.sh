#!/bin/sh
# Run the PostgreSQL TLS tests against a fresh PostgreSQL 17.12 cluster.
set -eu
umask 077

fixture=$(mktemp -d "${TMPDIR:-/tmp}/writ-m10-tls.XXXXXX")
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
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
local all fixture_owner peer map=writfixture
hostssl postgres fixture_migrator,fixture_worker,fixture_readonly 127.0.0.1/32 scram-sha-256
hostssl postgres fixture_migrator,fixture_worker,fixture_readonly ::1/128 scram-sha-256
HBA
printf 'writfixture %s fixture_owner\n' "$(id -un)" > "$fixture/data/pg_ident.conf"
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
owner_sql -f "$project/writer_admission.sql" -f "$project/ledger_foundation.sql"
owner_sql -f "$project/test_writer_admission.sql"
(
    export PATH="$pgbin:$PATH" LC_ALL=C
    export PGHOST="$fixture/socket" PGPORT="$port" PGUSER=fixture_owner PGDATABASE=postgres
    python3 -B "$project/test_concurrency.py"
    python3 -B "$project/test_fence_receipt.py"
)
migrator_password=$(openssl rand -hex 20)
worker_password=$(openssl rand -hex 20)
readonly_password=$(openssl rand -hex 20)
owner_sql <<SQL
CREATE ROLE fixture_migrator LOGIN PASSWORD '$migrator_password';
CREATE ROLE fixture_worker LOGIN PASSWORD '$worker_password';
CREATE ROLE fixture_readonly LOGIN PASSWORD '$readonly_password';
ALTER ROLE fixture_readonly SET default_transaction_read_only = on;
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE postgres TO fixture_migrator, fixture_worker, fixture_readonly;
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
INSERT INTO writ_ledger.scope_role VALUES ('integration', 'worker', 'fixture_worker');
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
SQL

export WRIT_M10_TEST_POSTGRES_CA="$fixture/ca.pem"
export WRIT_M10_TEST_POSTGRES_WRONG_CA="$fixture/wrong-ca.pem"
export WRIT_M10_TEST_POSTGRES_DSN="host=localhost port=$port dbname=postgres user=fixture_migrator password=$migrator_password"
export WRIT_M10_TEST_POSTGRES_WORKER_DSN="host=localhost port=$port dbname=postgres user=fixture_worker password=$worker_password"
export WRIT_M10_TEST_POSTGRES_READONLY_DSN="host=localhost port=$port dbname=postgres user=fixture_readonly password=$readonly_password"
cargo test --locked --manifest-path "$project/Cargo.toml" --test migration_live -- \
    --ignored --nocapture --skip restarted_server_retains_the_fence_audit_and_exact_time_floor \
    --skip live_admission_replay_contention_measurement
if [ "${WRIT_M10_TEST_BENCHMARK:-1}" != 0 ]; then
    cargo test --locked --manifest-path "$project/Cargo.toml" --test migration_live -- \
        --ignored --nocapture live_admission_replay_contention_measurement
fi

pg pg_ctl -D "$fixture/data" -m fast -w restart -l "$fixture/server.log"
server_pid=$(head -n 1 "$fixture/data/postmaster.pid")
if [ -r "/proc/$server_pid/status" ]; then
    awk '/^VmRSS:/ {print "restarted postmaster RSS (excludes backends):", $2, $3}' "/proc/$server_pid/status"
fi
du -sk "$fixture/data"
cargo test --locked --manifest-path "$project/Cargo.toml" --test migration_live -- \
    --ignored --nocapture restarted_server_retains_the_fence_audit_and_exact_time_floor
audit=$(owner_sql -Atc "
    SELECT epoch, event_class, code
    FROM writ_ledger.audit_event WHERE tenant = 'integration' AND project = 'worker'
    ORDER BY sequence")
test "$audit" = '1|refusal|TEST_FIRST_OWNER
1|clock|startup
2|refusal|TEST_SUCCESSOR'

test "$(owner_sql -Atc "SELECT count(*) FROM writ_ledger.audit_event WHERE code = 'UNEXPECTED_COMMIT'")" = 0
