"""Exercise PostgreSQL admission and replay fencing in a disposable database."""

from concurrent.futures import ThreadPoolExecutor
import os
from select import select
from subprocess import PIPE, Popen, TimeoutExpired, run

PSQL = ("psql", "-XAtwq", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose")
BOUND = "'writ-admission-test','project',repeat('a',64),repeat('b',64)"
ADMIT = f"SELECT admitted_epoch FROM writ_migration.record_admission({BOUND},1);"
ADVANCE = f"SELECT epoch FROM writ_migration.advance_fence({BOUND},1);"
READ = f"SELECT epoch,admitted_epoch FROM writ_migration.read_admission({BOUND},NULL);"


def query(sql):
    return run((*PSQL, "-c", sql), check=True, text=True, capture_output=True, timeout=5).stdout.strip()


def expect(actual, expected):
    if actual != expected:
        raise RuntimeError(f"expected {expected!r}, got {actual!r}")


def main():
    query(f"INSERT INTO writ_migration.writer_admission VALUES ({BOUND},1,NULL);")
    try:
        with ThreadPoolExecutor(max_workers=2) as clients:
            expect(list(clients.map(query, (ADMIT, ADMIT))), ["1", "1"])
            environment = dict(os.environ, PGCONNECT_TIMEOUT="5")
            with Popen(PSQL, stdin=PIPE, stdout=PIPE, text=True, env=environment) as holder:
                try:
                    holder.stdin.write(f"BEGIN; SET LOCAL statement_timeout='2s'; {ADMIT}\n")
                    holder.stdin.flush()
                    # The output line proves this transaction has acquired its replay lock.
                    ready, _, _ = select([holder.stdout], [], [], 5)
                    if not ready:
                        raise RuntimeError("replay session ended before acquiring its lock")
                    expect(holder.stdout.readline().strip(), "1")
                    expect(query(f"SET lock_timeout='100ms'; {ADMIT}"), "1")
                    blocked = run(
                        (*PSQL, "-c", f"SET lock_timeout='100ms'; {ADVANCE}"),
                        text=True, capture_output=True, timeout=5,
                    )
                    if blocked.returncode == 0 or "55P03:" not in blocked.stderr:
                        raise RuntimeError("fence advance did not wait for the replay transaction")
                finally:
                    try:
                        holder.stdin.close()
                    finally:
                        try:
                            holder.wait(timeout=5)
                        except TimeoutExpired:
                            holder.kill()
                            holder.wait()
            expect(sorted(clients.map(query, (ADVANCE, ADVANCE))), ["", "2"])
        expect(query(READ), "2|1")
    finally:
        query("DELETE FROM writ_migration.writer_admission WHERE tenant='writ-admission-test' AND project='project';")


if __name__ == "__main__":
    main()
