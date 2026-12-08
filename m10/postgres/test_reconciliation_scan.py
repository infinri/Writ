"""An interleaved dispatch must survive an authenticated observer's stale scan."""
import sys

from test_concurrency import expect, query
from test_policy_order import refuse

BOUND = "'reconcile-race','project',repeat('a',64),repeat('b',64),1"
SCAN = f"""SELECT idempotency_key,status,permit FROM writ_ledger.read_pending_execution({BOUND})
           ORDER BY idempotency_key"""
HEADER = "'writ-reconciliation/2'"
FINGERPRINT = "'sha256:' || repeat('a',64)"


def first_only(assumed_status):
    return f"""SELECT * FROM writ_ledger.reconcile_execution({BOUND}, ARRAY['first'],
        ARRAY[{FINGERPRINT}],ARRAY[8781]::bigint[],ARRAY[{HEADER},'{assumed_status}/unknown_reconcile'])"""


def main(stage):
    if stage == "scan":
        empty_scope = BOUND.replace("reconcile-race", "observe-contest")
        expect(query(f"""SELECT * FROM writ_ledger.reconcile_execution({empty_scope},
            '{{}}'::text[],'{{}}'::text[],'{{}}'::bigint[],ARRAY[{HEADER}])"""), "1|0|0|0")
        refuse("BEGIN ISOLATION LEVEL REPEATABLE READ;" + first_only("dispatched"), "W0001:")
        expect(query(SCAN), "first|dispatched|8781")
        return
    if stage == "restart":
        expect(query(SCAN), "first|unknown_reconcile|8781")
        expect(query(first_only("unknown_reconcile")), "1|0|0|0")
        return
    expect(query(SCAN), "first|dispatched|8781\nlater|dispatched|8782")
    refuse(first_only("dispatched"), "W0001:")
    # A legacy empty proof set used to sweep every pending dispatch.
    refuse(f"""SELECT * FROM writ_ledger.reconcile_execution({BOUND},
        '{{}}'::text[],'{{}}'::text[],'{{}}'::bigint[],'{{}}'::text[])""", "W0001:")
    expect(query(SCAN), "first|dispatched|8781\nlater|dispatched|8782")
    expect(query(f"""SELECT observed FROM writ_ledger.observe_execution({BOUND},'later',
        'sha256:' || repeat('b',64),'writ-observation/1/observed_success/8782')"""), "t")
    expect(query(SCAN), "first|dispatched|8781")
    refuse(first_only("unknown_reconcile"), "W0001:")
    expect(query(first_only("dispatched")), "1|0|0|1")
    refuse(first_only("dispatched"), "W0001:")
    expect(query(first_only("unknown_reconcile")), "1|0|0|0")


if __name__ == "__main__":
    main(sys.argv[1])
