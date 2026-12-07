"""Verify tenant quota serialization across projects on disposable PostgreSQL."""

from select import select
from subprocess import PIPE, Popen, run

from test_concurrency import PSQL, expect, query

TENANT = "writ-quota-contention-test"
RECEIPT = """
INSERT INTO writ_ledger.execution_receipt (tenant, project, idempotency_key, fingerprint, status)
VALUES ('writ-quota-contention-test', '{project}', '{project}', 'sha256:' || repeat('a', 64), 'reserved');
"""


def insert_second(sqlstate, prefix=""):
    result = run(
        (*PSQL, "-c", prefix + RECEIPT.format(project="second")),
        text=True, capture_output=True, timeout=5,
    )
    if result.returncode == 0 or sqlstate + ":" not in result.stderr:
        raise RuntimeError(f"expected cross-project reservation refusal with SQLSTATE {sqlstate}")


def main():
    query(f"""
        INSERT INTO writ_migration.writer_admission (tenant, project, source_digest, staged_digest, epoch)
        SELECT '{TENANT}', project, repeat('a', 64), repeat('b', 64), 1
        FROM (VALUES ('first'), ('second')) AS projects(project);
        INSERT INTO writ_ledger.tenant_quota VALUES ('{TENANT}', 1, 0);
    """)
    try:
        with Popen(PSQL, stdin=PIPE, stdout=PIPE, text=True) as holder:
            try:
                holder.stdin.write(
                    "BEGIN; SET LOCAL idle_in_transaction_session_timeout='5s'; "
                    + RECEIPT.format(project="first") + "SELECT 'held';\n"
                )
                holder.stdin.flush()
                ready, _, _ = select([holder.stdout], [], [], 5)
                if not ready:
                    raise RuntimeError("first project did not obtain the tenant quota lock")
                expect(holder.stdout.readline().strip(), "held")
                insert_second("55P03", "SET lock_timeout='100ms'; ")
                holder.stdin.write("COMMIT;\n")
                holder.stdin.close()
                expect(holder.wait(timeout=5), 0)
            finally:
                if holder.poll() is None:
                    holder.kill()
                    holder.wait()
        insert_second("23514")
        expect(query(f"""
            SELECT project, quota.outstanding
            FROM writ_ledger.execution_receipt JOIN writ_ledger.tenant_quota AS quota USING (tenant)
            WHERE tenant = '{TENANT}';
        """), "first|1")
    finally:
        query(f"""
            DELETE FROM writ_ledger.execution_receipt WHERE tenant = '{TENANT}';
            DELETE FROM writ_ledger.tenant_quota WHERE tenant = '{TENANT}';
            DELETE FROM writ_migration.writer_admission WHERE tenant = '{TENANT}';
        """)


if __name__ == "__main__":
    main()
