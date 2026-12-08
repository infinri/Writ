"""Consumptions and live policy publication serialize on the same admitted scope."""
from select import select
from subprocess import PIPE, Popen, run

from test_concurrency import PSQL, expect, query

ADMIN = "SET SESSION AUTHORIZATION fixture_worker;"
RUNTIME = "SET SESSION AUTHORIZATION fixture_takeover;"
BINDING = "'integration','acceptance-test',repeat('a',64),repeat('b',64),1"
REQUIREMENTS = """'{"acceptance_policy_bundle_sha":"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","acceptance_policy_id":"review","acceptance_policy_version":"1","criteria":[{"criterion_id":"build","required_class":"mechanical"}]}'"""


def publish(binding, expected):
    return (f"SELECT revision,committed FROM writ_ledger.publish_acceptance_policy({binding},{expected},"
            f"""{REQUIREMENTS},'{{"file.write":["accepted"]}}','2026-12-08T00:00:00Z',"""
            "'operator','issuer','channel','test-evidence');")


def refuse(sql, code):
    result = run((*PSQL, "-c", sql), text=True, capture_output=True, timeout=5)
    if result.returncode == 0 or code not in result.stderr:
        raise RuntimeError(f"missing database refusal {code}")


def main():
    read = f"SELECT states FROM writ_ledger.read_acceptance_prerequisites({BINDING},'file.write');"
    refuse(RUNTIME + publish(BINDING, 0), "42501:")
    expect(query(ADMIN + publish(BINDING, 0)), "1|t")
    expect(query(ADMIN + publish(BINDING, 0)), "1|f")
    with Popen(PSQL, stdin=PIPE, stdout=PIPE, text=True) as holder:
        try:
            holder.stdin.write(RUNTIME + "BEGIN; SET LOCAL idle_in_transaction_session_timeout='5s';" + read + "\n")
            holder.stdin.flush()
            if not select([holder.stdout], [], [], 5)[0]:
                raise RuntimeError("policy consumer failed to obtain the scope lock")
            expect(holder.stdout.readline().strip(), "{accepted}")
            refuse(ADMIN + "SET lock_timeout='100ms';" + publish(BINDING, 1), "55P03:")
            holder.stdin.write("COMMIT;\n")
            holder.stdin.close()
            expect(holder.wait(timeout=5), 0)
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait()
    expect(query(ADMIN + publish(BINDING, 1)), "2|t")
    expect(query(ADMIN + publish(BINDING, 0)), "2|")
    stale_epoch = BINDING[:-1] + "2"
    expect(query(ADMIN + publish(stale_epoch, 2)), "|")
    refuse(RUNTIME + "BEGIN ISOLATION LEVEL REPEATABLE READ;" + read, "current committed state")
    expect(query("SELECT count(*) FROM writ_ledger.acceptance_policy_revision WHERE project='acceptance-test'"), "2")


if __name__ == "__main__":
    main()
