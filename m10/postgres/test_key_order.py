"""Verify key use and revocation lock ordering across separate admitted scopes."""

from select import select
from subprocess import PIPE, Popen, run

from test_concurrency import PSQL, expect, query

CONSUMER = "SET SESSION AUTHORIZATION fixture_takeover;"
CUSTODIAN = "SET SESSION AUTHORIZATION fixture_worker;"
BINDING = "'integration','{}',repeat('a',64),repeat('b',64),1"
DIGEST = "'sha256:' || repeat('6',64)"
LOOKUP = (f"SELECT revoked FROM writ_ledger.key_revoked({BINDING.format('key-consumer')},"
          f"'ingress/ordering',{DIGEST});")
ACTOR = '{"endpoint":"admin.sock","os_principal":"uid:42","pid":123,"principal_kind":"os","verified_by":"so_peercred"}'
REVOKE = (f"SELECT recorded FROM writ_ledger.revoke_key({BINDING.format('key-custodian')},"
          f"NULL,'ingress',{DIGEST},'2026-12-08T00:00:00Z','{ACTOR}','ordering check');")


def main():
    with Popen(PSQL, stdin=PIPE, stdout=PIPE, text=True) as holder:
        try:
            holder.stdin.write(CONSUMER + "BEGIN; SET LOCAL idle_in_transaction_session_timeout='5s';" + LOOKUP + "\n")
            holder.stdin.flush()
            if not select([holder.stdout], [], [], 5)[0]:
                raise RuntimeError("consumer did not acquire the key lock")
            expect(holder.stdout.readline().strip(), "f")
            blocked = run((*PSQL, "-c", CUSTODIAN + "SET lock_timeout='100ms';" + REVOKE),
                          text=True, capture_output=True, timeout=5)
            if blocked.returncode == 0 or "55P03:" not in blocked.stderr:
                raise RuntimeError("concurrent custodian did not wait for the consuming transaction")
            holder.stdin.write("COMMIT;\n")
            holder.stdin.close()
            expect(holder.wait(timeout=5), 0)
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait()
    expect(query(CUSTODIAN + REVOKE), "t")
    expect(query(CONSUMER + LOOKUP), "t")
    stale = run((*PSQL, "-c", CONSUMER + "BEGIN ISOLATION LEVEL REPEATABLE READ;" + LOOKUP),
                text=True, capture_output=True, timeout=5)
    if stale.returncode == 0 or "key authority requires current committed state" not in stale.stderr:
        raise RuntimeError("consumer accepted a transaction retaining an old snapshot")


if __name__ == "__main__":
    main()
