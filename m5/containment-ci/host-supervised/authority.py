"""Host-side binding and single-use admission. Install only in the protected control plane."""
from contextlib import ExitStack
import hashlib
import os
import secrets
import sqlite3
import stat
import subprocess
import tempfile
import time

from gate_evidence import DIGESTS, MANIFEST, REF, REPO, check_binding, check_facts, encode, parse, validate

APPROVAL_NAMESPACE = "writ-m5a12-approval-v1"
ATTEMPT_SECONDS = 3000
RECORD_LIMIT = 65536


def read_evidence_record(path, owner_uid=None, *, limit=RECORD_LIMIT):
    """Read one stable regular record, optionally enforcing protected producer ownership."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode)
                or (owner_uid is not None and (before.st_uid != owner_uid or before.st_mode & 0o027))
                or before.st_nlink != 1 or not 0 < before.st_size <= limit):
            raise ValueError("evidence record has unsafe metadata or size")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (len(raw) != before.st_size or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise ValueError("evidence record changed during read")
        return raw


def verify_signature(allowed_signers, signature, payload, principal, namespace):
    """Verify a signature file or the exact bytes captured by a bounded reader."""
    with ExitStack() as resources:
        descriptors = ()
        if isinstance(signature, bytes):
            snapshot = resources.enter_context(tempfile.TemporaryFile())
            snapshot.write(signature)
            snapshot.seek(0)
            descriptor = snapshot.fileno()
            descriptors = (descriptor,)
            signature = f"/proc/self/fd/{descriptor}"
        subprocess.run(["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(allowed_signers),
                        "-I", principal, "-n", namespace, "-s", str(signature)],
                       input=payload, stdout=subprocess.DEVNULL, check=True, timeout=10,
                       pass_fds=descriptors)


def open_ledger(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.execute("PRAGMA synchronous=FULL")
    db.execute("""CREATE TABLE IF NOT EXISTS attempts (
        id TEXT PRIMARY KEY, binding BLOB NOT NULL, deadline INTEGER NOT NULL,
        state TEXT NOT NULL, evidence_sha256 TEXT, reason TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS pending_status (
        attempt_id TEXT PRIMARY KEY REFERENCES attempts(id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS publication_intent (
        slot INTEGER PRIMARY KEY CHECK(slot=1), attempt_id TEXT NOT NULL, status TEXT NOT NULL)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_active ON attempts ((1))
        WHERE state IN ('admitted','running','evidenced','recovering','eligible')""")
    return db


def issue(db, facts, *, now=None):
    now = int(time.time()) if now is None else now
    check_facts(facts)
    record = dict(facts, run_id=secrets.token_hex(32), issued=now, expires=now+300)
    payload = encode(record)
    db.execute("INSERT INTO attempts(id,binding,deadline,state) VALUES(?,?,?,'issued')",
               (record["run_id"], payload, now + ATTEMPT_SECONDS))
    return payload


def consume(db, payload, signature, allowed_signers, current_facts, *, now=None):
    verify_signature(allowed_signers, signature, payload, "owner", APPROVAL_NAMESPACE)
    record = parse(payload)
    check_binding(record)
    now = int(time.time()) if now is None else now
    facts = {k:v for k,v in record.items() if k not in ("run_id","issued","expires")}
    if encode(facts) != encode(current_facts) or not record["issued"] <= now < record["expires"]:
        raise ValueError("stale approval")
    cursor = db.execute("""UPDATE attempts SET state='admitted'
                           WHERE id=? AND binding=? AND state='issued'
                           AND NOT EXISTS (SELECT 1 FROM publication_intent)""",
                        (record["run_id"], payload))
    if cursor.rowcount != 1:
        raise ValueError("unissued or consumed approval, or unresolved status write")
    return record["run_id"]


def evidence(db, run_id, raw, manifest, signature, controller_signers, *, now=None):
    now = int(time.time()) if now is None else now
    row = db.execute("SELECT binding FROM attempts WHERE id=? AND state='running' AND deadline>?",
                     (run_id,now)).fetchone()
    if not row:
        raise ValueError("inactive attempt")
    try:
        verify_signature(controller_signers, signature, raw, "controller", "writ-m5a12-results-v1")
        validate(raw, parse(row[0]), manifest)
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
        fail(db,run_id,"invalid-evidence")
        raise
    cursor = db.execute("UPDATE attempts SET state='evidenced',evidence_sha256=? WHERE id=? AND state='running'",
                        (hashlib.sha256(raw).hexdigest(),run_id))
    if cursor.rowcount != 1:
        raise ValueError("attempt interrupted")


def fail(db, run_id, reason):
    db.execute("""UPDATE attempts SET state='recovering', reason=COALESCE(reason, ?) WHERE id=?
                  AND state IN ('admitted','running','evidenced','eligible','recovering')""",(reason,run_id))


def reconcile_after_restart(db):
    db.execute("""UPDATE attempts SET state='recovering', reason='controller-restarted'
                  WHERE state IN ('admitted','running','evidenced','eligible')""")
    db.execute("UPDATE attempts SET state='expired' WHERE state='issued'")


def absence_record(binding, evidence_sha256):
    return encode({"binding": binding, "evidence_sha256": evidence_sha256,
                   "absent": ["guest", "overlay", "seed", "ephemeral_credentials"]})


def confirm_absence(db, run_id, receipt, signature, observer_key, *, now=None):
    # The independent observer signs its own hypervisor and storage readback.
    verify_signature(observer_key, signature, receipt, "observer", "writ-m5a12-absence-v1")
    row = db.execute("SELECT binding,state,deadline,evidence_sha256 FROM attempts WHERE id=?", (run_id,)).fetchone()
    if not row or row[1] not in ("recovering","evidenced"):
        raise ValueError("unexpected cleanup stage")
    if receipt != absence_record(parse(row[0]), row[3]):
        raise ValueError("cleanup unconfirmed")
    now = int(time.time()) if now is None else now
    state = "eligible" if row[1] == "evidenced" and now < row[2] else "failed"
    cursor = db.execute("UPDATE attempts SET state=? WHERE id=? AND state=?",(state,run_id,row[1]))
    if cursor.rowcount != 1:
        raise ValueError("attempt interrupted")
    return state
