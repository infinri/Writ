"""A second PostgreSQL login cannot advance or silently rebind a worker's revision."""
import json
from select import select
from subprocess import PIPE, Popen

from test_concurrency import PSQL, expect, query
from test_policy_order import refuse

SCOPE = "'workflow-test','project',repeat('a',64),repeat('b',64),1"
BUNDLE = "'sha256:'||repeat('b',64)"
MATERIAL = "'sha256:'||repeat('c',64)"
WORKER = "SET SESSION AUTHORIZATION fixture_worker;"
ADMIN = "SET SESSION AUTHORIZATION fixture_takeover;"


def administer(create, scope=SCOPE):
    initial = "'task','draft'" if create else "NULL,NULL"
    return (f"SELECT outcome FROM writ_ledger.administer_workflow({scope},'item',{initial},"
            f"'snapshot',{MATERIAL},{BUNDLE},'operator','issuer','channel','evidence','2026-11-01T00:00:00Z');")


def action(phase, revision, name="item", expected=None, key="effect"):
    body = json.dumps({"tenant_id": "workflow-test", "project_id": "project", "idempotency_key": key,
                       "expected_state_revision": expected, "action": {"kind": "file.write",
                       "resource": {"canonical_resource_id": "file:one"}, "attributes": {"workflow_id": name}}})
    return (f"SELECT outcome FROM writ_ledger.{phase}_sealed_allow({SCOPE},'ingress/workflow-test',"
            f"{MATERIAL},'{key}','{body}',{BUNDLE},{revision});")


def main():
    query(f"""
        INSERT INTO writ_migration.writer_admission VALUES ({SCOPE},1);
        INSERT INTO writ_ledger.scope_role VALUES ('workflow-test','project','fixture_worker'),
            ('workflow-test','project','fixture_takeover'),('workflow-test','project','fixture_observer');
        INSERT INTO writ_ledger.tenant_quota VALUES ('workflow-test',5,0);
        INSERT INTO writ_ledger.workflow_custodian VALUES ('workflow-test','project','fixture_takeover');
        INSERT INTO writ_ledger.authorization_revision VALUES ('workflow-test','project',1,{BUNDLE},1,'fixture_takeover');
        INSERT INTO writ_ledger.workflow_protection VALUES ('workflow-test','project',1,ARRAY['accepted'],'[]');
        INSERT INTO writ_ledger.acceptance_policy_revision VALUES ('workflow-test','project',1,
            '{{"acceptance_policy_bundle_sha":"digest"}}','{{}}','now','operator','issuer','channel','evidence',1,'fixture_takeover');
        INSERT INTO writ_ledger.key_registry VALUES ('ingress/workflow-test','ingress',{MATERIAL});
        INSERT INTO writ_ledger.takeover_sink VALUES ('workflow-test','project','sink','fixture_observer');
    """)
    refuse(WORKER + administer(True), "42501:")
    refuse(WORKER + "UPDATE writ_ledger.workflow_revision SET revision=20;", "42501:")
    expect(query(ADMIN + administer(False)), "unknown")
    expect(query(ADMIN + administer(True).replace("'draft'", "'accepted'")), "protected")
    expect(query(ADMIN + administer(True)), "committed")
    expect(query(ADMIN + administer(True)), "exists")
    expect(query(WORKER + action("reserve", 42)), "revision")
    expect(query(WORKER + action("reserve", 0, "other")), "revision")
    expect(query(WORKER + action("reserve", 0, expected=42)), "revision")
    expect(query(WORKER + action("reserve", 0)), "reserved")
    expect(query(WORKER + action("reserve", 0)), "resumed")
    with Popen(PSQL, stdin=PIPE, stdout=PIPE, text=True) as holder:
        try:
            holder.stdin.write(WORKER + "BEGIN; SET LOCAL idle_in_transaction_session_timeout='5s';" +
                               action("reserve", 0) + "\n")
            holder.stdin.flush()
            if not select([holder.stdout], [], [], 5)[0]:
                raise RuntimeError("worker failed to hold the current revision")
            expect(holder.stdout.readline().strip(), "resumed")
            refuse(ADMIN + "SET lock_timeout='100ms';" + administer(False), "55P03:")
            holder.stdin.write("COMMIT;\n")
            holder.stdin.close()
            expect(holder.wait(timeout=5), 0)
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait()
    expect(query(ADMIN + administer(False)), "committed")
    for decision in (0, 1):
        expect(query(WORKER + action("reserve", decision)), "revision")
        expect(query(WORKER + action("dispatch", decision)), "revision")
    expect(query("SELECT revision FROM writ_ledger.workflow_reservation WHERE tenant='workflow-test'"), "0")
    expect(query("SELECT status,permit IS NULL FROM writ_ledger.execution_receipt WHERE tenant='workflow-test'"), "reserved|t")
    expect(query(WORKER + action("reserve", 1, expected=1, key="new")), "reserved")
    expect(query(WORKER + action("dispatch", 1, expected=1, key="new")), "dispatched")


if __name__ == "__main__":
    main()
