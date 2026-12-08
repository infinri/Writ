"""Exercise the scoped PostgreSQL observer at contention and restart."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import sys

from test_concurrency import expect, query


def observe(permit, status):
    return query(f"""
        SELECT epoch,observed FROM writ_ledger.observe_execution(
            'observe-contest','project',repeat('a',64),repeat('b',64),1,
            'item','sha256:' || repeat('e',64),'writ-observation/1/{status}/{permit}')""")


if __name__ == "__main__":
    if sys.argv[1] == "restart":
        expect(observe(10787, "observed_failure"), "1|f")
        expect(observe(10788, "observed_success"), "1|f")
    else:
        # A mismatched observation arrives first, before the correct workers contend.
        for token in ("observed_success", "writ-observation/1/observed_success/010787",
                      "writ-observation/2/observed_success/10787"):
            expect(query(f"""SELECT epoch,observed FROM writ_ledger.observe_execution(
                'observe-contest','project',repeat('a',64),repeat('b',64),1,
                'item','sha256:' || repeat('e',64),'{token}')"""), "1|f")
        expect(observe(10788, "observed_success"), "1|f")
        barrier = Barrier(3)
        def worker(attempt):
            barrier.wait(timeout=5)
            return observe(*attempt)
        with ThreadPoolExecutor(3) as pool:
            first, second, foreign = pool.map(worker, [
                (10787, "observed_success"), (10787, "observed_success"), (10788, "observed_failure")])
        expect(sorted((first, second)), ["1|f", "1|t"])
        expect(foreign, "1|f")
