"""Use a grant from the joined M4 ceremony to exercise transaction ordering."""
import os
import sys
from contextlib import contextmanager
from select import select
from subprocess import PIPE, Popen, run

from test_concurrency import PSQL, expect

TENANT = "fixture-tenant"
PROJECT = "fixture-project"
WORKER = "SET SESSION AUTHORIZATION fixture_worker;"
STATE = """
SELECT
    (SELECT outstanding FROM writ_ledger.tenant_quota WHERE tenant='fixture-tenant'),
    (SELECT count(*) FROM writ_ledger.m4_grant_use WHERE idempotency_key='m4-race'),
    (SELECT count(*) FROM writ_ledger.execution_receipt WHERE idempotency_key='m4-race'),
    (SELECT count(*) FROM writ_ledger.allow_reservation_event WHERE idempotency_key='m4-race'),
    (SELECT count(*) FROM writ_ledger.sink_dispatch WHERE idempotency_key='m4-race'),
    (SELECT next_permit FROM writ_ledger.permit_allocator WHERE singleton);
"""


def psql(sql, *, success=True):
    result = run(PSQL, input=sql, text=True, capture_output=True, timeout=8)
    if success:
        if result.returncode:
            raise RuntimeError(result.stderr)
        return result.stdout.strip()
    if not result.returncode or "55P03:" not in result.stderr:
        raise RuntimeError(f"expected a blocked concurrent transaction: {result.stderr}")


@contextmanager
def hold(sql, expected):
    with Popen(PSQL, stdin=PIPE, stdout=PIPE, text=True) as holder:
        try:
            holder.stdin.write("BEGIN; SET LOCAL idle_in_transaction_session_timeout='8s';" + sql + "\n")
            holder.stdin.flush()
            for i, line in enumerate(expected):
                # readline may buffer an additional line, so wait only for the first result.
                if i == 0 and not select([holder.stdout], [], [], 6)[0]:
                    raise RuntimeError("holder failed to reach its lock")
                expect(holder.stdout.readline().strip(), line)
            yield
            holder.stdin.write("ROLLBACK;\n")
            holder.stdin.close()
            expect(holder.wait(timeout=5), 0)
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait()


def main(stage, label, key, material, body):
    os.environ.update(PGHOST=os.environ["WRIT_M10_TEST_OWNER_SOCKET"],
                      PGPORT=os.environ["WRIT_M10_TEST_PORT"], PGUSER="fixture_owner", PGDATABASE="postgres")
    # PostgreSQL quotes each argument. Read the bound facts from the consumed
    # ceremony once, then run the actual uses as the restricted worker login.
    def invocation(phase, receipt="m4-race", revision=1):
        sql = """
            SELECT format(
                'SELECT outcome FROM writ_ledger.use_m4_grant(%L,%L,repeat(''a'',64),repeat(''b'',64),1,
                  %L,%L,%L,%L,%L,%L,%L,%L,%L,%L,%L,%L,%L::bigint);',
                :'tenant',:'project',:'key',:'material',:'receipt',:'body',a.binding::jsonb->>'action_kind',
                a.policy_bundle_sha,:'label',:'phase',a.binding,a.requester_issuer,a.agent_subject,a.approved_at,:'revision')
            FROM writ_ledger.current_m4_grant(:'tenant',:'project',:'label') a;
        """
        args = []
        for name, value in dict(tenant=TENANT, project=PROJECT, key=key, material=material,
                                label=label, phase=phase, receipt=receipt, body=body, revision=revision).items():
            args.extend(("-v", f"{name}={value}"))
        statement = run((*PSQL, *args), input=sql, capture_output=True, text=True,
                        check=True, timeout=5).stdout.strip()
        if not statement:
            raise RuntimeError("missing consumed M4 decision")
        return statement

    reserve, dispatch = invocation("reserve"), invocation("dispatch")
    if stage == "after":
        # The intervening signed M4 role withdrawal has committed in a
        # different connection. No permit may appear, even for the prior holder.
        state = psql(STATE)
        expect(psql(WORKER + dispatch), "revoked")
        expect(psql(WORKER + reserve), "revoked")
        expect(psql(STATE), state)
        expect(state.split("|")[1:5], ["1", "1", "1", "0"])
        return
    if stage != "before":
        raise ValueError("unknown fixture phase")
    expect(psql(WORKER + invocation("reserve", "m4-other-key")), "mismatch")
    expect(psql(WORKER + invocation("reserve", revision=0)), "revision")
    baseline = psql(STATE)
    expect(baseline.split("|")[1:5], ["0", "0", "0", "0"])

    # This no-op exercises the live role table's authority-change trigger and
    # rolls back. The actual withdrawal is a separately authenticated ceremony.
    role_write = """UPDATE writ_ledger.m4_approver_role SET withdrawn=withdrawn
        WHERE tenant='fixture-tenant' AND project='fixture-project' AND NOT withdrawn
        AND issuer='writ-local' AND subject='alice' AND permission='approver' RETURNING assignment IS NOT NULL;"""
    global_withdrawal_lock = "SELECT singleton FROM writ_ledger.m4_identity_fence WHERE singleton FOR UPDATE;"
    with hold(WORKER + reserve + dispatch, ["reserved", "dispatched"]):
        psql("SET lock_timeout='150ms';" + role_write, success=False)
        psql("SET lock_timeout='150ms';" + global_withdrawal_lock, success=False)
    expect(psql(STATE), baseline)
    with hold(role_write, ["t"]):
        psql(WORKER + "SET lock_timeout='150ms';" + reserve, success=False)
    expect(psql(STATE), baseline)

    expect(psql(WORKER + reserve), "reserved")
    expect(psql(WORKER + reserve), "resumed")
    state = psql(STATE).split("|")
    expect(state, [str(int(baseline.split("|")[0]) + 1), "1", "1", "1", "0",
                   baseline.split("|")[-1]])
    with hold(role_write, ["t"]):
        psql(WORKER + "SET lock_timeout='150ms';" + dispatch, success=False)
    with hold(global_withdrawal_lock, ["t"]):
        psql(WORKER + "SET lock_timeout='150ms';" + dispatch, success=False)
    expect(psql(STATE).split("|"), state)


if __name__ == "__main__":
    main(*sys.argv[1:])
