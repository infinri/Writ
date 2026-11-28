"""Single reconciliation pass for an independently supervised host watchdog."""
import subprocess
import time
from pathlib import Path

from authority import confirm_absence, fail
from controller import observer_receipt


def reconcile(db, control_bin, observer_key, receipts, *, now=None):
    """Adapters run from the immutable control install and rediscover partial acquisitions."""
    started = int(time.time()) if now is None else now
    db.execute("UPDATE attempts SET state='expired' WHERE state='issued' AND deadline-2700<=?", (started,))
    for run_id,state,deadline in db.execute(
        "SELECT id,state,deadline FROM attempts WHERE state IN ('admitted','running','evidenced','eligible','recovering')"
    ).fetchall():
        if state != "recovering" and deadline > started:
            continue
        fail(db,run_id,"watchdog")
        # Keep the failed attempt in recovery until the observer verifies absence.
        subprocess.run([control_bin/"destroy-attempt",run_id],stdin=subprocess.DEVNULL,
                       timeout=60,check=True)
        subprocess.run([control_bin/"request-absence-observation",run_id],stdin=subprocess.DEVNULL,
                       timeout=30,check=True)
        receipt, signature = observer_receipt(receipts, run_id)
        confirm_absence(db,run_id,receipt,signature,observer_key,now=now)


if __name__=="__main__":
    import sqlite3
    from controller import RECEIPTS, STATE

    state=STATE/"controller.sqlite"
    connection=sqlite3.connect(state.as_uri()+"?mode=rw",uri=True,isolation_level=None)
    try:
        reconcile(connection,Path("/opt/writ-ci-host/bin"),Path("/etc/writ-ci-host/observer.allowed"),
                  RECEIPTS)
    finally:
        connection.close()
