"""Stage a stopped fault guest's report and finalize its independent receipt.

The isolated backend supplies the observed bytes from
/var/lib/writ-ci/fault-report.json and holds its lifecycle lock. The dedicated
fault ledger is opened by protected callers. A child already has an owner
plan, a durable launch claim and a fault-running row before stopped-disk
collection. The observer performs its own host inventory before signing the
receipt bytes. No function here launches, destroys or observes a VM.
"""

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

from authority import ATTEMPT_SECONDS, absence_record, verify_signature
from controller import write_owner_record as write_private
from fault_evidence import (
    REPORT_NAMESPACE, validate_fault_report_payload, verify_authorized_fault_report, verify_fault_plan,
)
from gate_evidence import check_binding, encode, parse

LIMIT = 65536
ROOT_UID = 0
LEDGER_NAME = "fault-controller.sqlite"
FILES = {"plan.json", "plan.json.sig", "report.json", "report.json.sig"}


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID or info.st_mode & 0o077:
        raise ValueError("expected a root-private fault evidence directory")


def read_bounded(path, *, protected=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT
                or (protected and (info.st_uid != ROOT_UID or info.st_mode & 0o077
                                   or info.st_nlink != 1))):
            raise ValueError("invalid fault evidence file metadata")
        raw = stream.read(LIMIT + 1)
        after = os.fstat(stream.fileno())
        if (len(raw) != info.st_size or (after.st_mtime_ns, after.st_ctime_ns)
                != (info.st_mtime_ns, info.st_ctime_ns)):
            raise ValueError("fault evidence changed during read")
        return raw


def child_row(db, binding, states):
    check_binding(binding)
    row = db.execute(
        "SELECT state, deadline, evidence_sha256 FROM attempts WHERE id=? AND binding=?",
        (binding["run_id"], encode(binding)),
    ).fetchone()
    if not row or row[0] not in states:
        raise ValueError("no exact child attempt at the required fault stage")
    return row


def require_autocommit(db):
    if db.isolation_level is not None or db.in_transaction:
        raise ValueError("fault evidence requires its dedicated autocommit ledger")


def verify_pending_report(path, plan, raw, owner_signers, controller_signers, parent_binding):
    private_directory(path)
    if {entry.name for entry in path.iterdir()} != FILES:
        raise ValueError("fault pending report is incomplete")
    if (read_bounded(path / "plan.json", protected=True) != plan
            or read_bounded(path / "report.json", protected=True) != raw):
        raise ValueError("fault pending report differs from the approved plan or stopped disk")
    plan_sig = read_bounded(path / "plan.json.sig", protected=True)
    report_sig = read_bounded(path / "report.json.sig", protected=True)
    verify_fault_plan(plan, plan_sig, owner_signers, parent_binding=parent_binding)
    verify_signature(controller_signers, report_sig, raw, "controller", REPORT_NAMESPACE)


def record_stopped_fault_report(db, plan, plan_signature, owner_signers, *, parent_binding,
                                collected_raw, evidence_root, controller_key, controller_signers, now=None):
    """Stage the exact stopped-disk bytes and bind their digest in the child ledger."""
    require_autocommit(db)
    now_seconds = (lambda: int(time.time())) if now is None else (lambda: now)
    plan_sig = plan_signature if isinstance(plan_signature, bytes) else read_bounded(plan_signature)
    approved = verify_fault_plan(plan, plan_sig, owner_signers, parent_binding=parent_binding)
    child = approved["child_binding"]
    _, deadline, prior = child_row(db, child, {"fault-running"})
    if deadline != child["issued"] + ATTEMPT_SECONDS:
        raise ValueError("fault child ledger deadline differs from its admission")
    if prior is not None or deadline <= now_seconds():
        raise ValueError("fault attempt already has evidence or expired")
    validate_fault_report_payload(
        collected_raw, parent_binding=parent_binding, child_binding=child,
        approved_artifacts=approved["artifacts"], required_cases=approved["cases"],
    )

    private_directory(evidence_root)
    pending = evidence_root / ("." + child["run_id"] + ".pending")
    final = evidence_root / parent_binding["run_id"]
    if os.path.lexists(final):
        raise ValueError("parent fault evidence already finalized")
    if os.path.lexists(pending):
        verify_pending_report(pending, plan, collected_raw, owner_signers,
                              controller_signers, parent_binding)
    else:
        staged = Path(tempfile.mkdtemp(prefix=f".{child['run_id']}.staging-", dir=evidence_root))
        sync_directory(evidence_root)
        write_private(staged / "plan.json", plan)
        write_private(staged / "plan.json.sig", plan_sig)
        signature = subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", controller_key, "-n", REPORT_NAMESPACE],
            input=collected_raw, capture_output=True, check=True, timeout=10,
        ).stdout
        write_private(staged / "report.json", collected_raw)
        write_private(staged / "report.json.sig", signature)
        verify_pending_report(staged, plan, collected_raw, owner_signers,
                              controller_signers, parent_binding)
        # The protected backend lifecycle lock serializes publication.
        # Refuse any preexisting destination and retain the staging evidence.
        if os.path.lexists(pending):
            raise ValueError("fault pending report appeared during staging")
        staged.rename(pending)
    sync_directory(evidence_root)
    digest = hashlib.sha256(collected_raw).hexdigest()
    updated = db.execute(
        """UPDATE attempts SET state='fault-evidenced', evidence_sha256=?
           WHERE id=? AND binding=? AND state='fault-running'
           AND deadline=? AND deadline>? AND evidence_sha256 IS NULL""",
        (digest, child["run_id"], encode(child), deadline, now_seconds()),
    )
    if updated.rowcount != 1:
        raise ValueError("fault attempt interrupted while recording stopped-disk evidence")
    return digest


def fault_absence_payload(db, child_binding):
    """Give the independent observer the digest already recorded by the controller."""
    check_binding(child_binding)
    observed_binding, report_digest = fault_observation(db, child_binding["run_id"])
    if observed_binding != child_binding:
        raise ValueError("fault observer ledger binding differs from child attempt")
    return absence_record(child_binding, report_digest)


def fault_observation(db, child_id):
    """Read the evidenced child's exact binding and report hash for the observer."""
    if not isinstance(child_id, str) or not re.fullmatch(r"[0-9a-f]{64}", child_id):
        raise ValueError("invalid fault attempt ID")
    row = db.execute(
        "SELECT binding, evidence_sha256, deadline FROM attempts WHERE id=? AND state='fault-evidenced'",
        (child_id,),
    ).fetchone()
    if not row or not isinstance(row[1], str) or not re.fullmatch(r"[0-9a-f]{64}", row[1]):
        raise ValueError("no exact evidenced fault attempt")
    binding = parse(row[0])
    check_binding(binding)
    if binding["run_id"] != child_id or row[0] != encode(binding):
        raise ValueError("fault observer ledger binding differs from child attempt")
    if row[2] != binding["issued"] + ATTEMPT_SECONDS:
        raise ValueError("fault child ledger deadline differs from its admission")
    return binding, row[1]


def _install_receipt_file(path, data, evidence_root):
    # The backend lifecycle lock serializes finalization. Stage outside the
    # package so a partial write cannot occupy a required receipt path.
    if os.path.lexists(path):
        return
    with tempfile.TemporaryDirectory(prefix=".receipt-staging-", dir=evidence_root) as scratch:
        staged = Path(scratch) / path.name
        write_private(staged, data)
        if os.path.lexists(path):
            raise ValueError("fault cleanup receipt appeared during staging")
        staged.rename(path)


def finalize_fault_report(db, receipt, receipt_signature, *, evidence_root, parent_binding,
                          child_binding, owner_signers, controller_signers, observer_signers, now=None):
    """Finalize the package exclusively after verifying the observer's receipt."""
    require_autocommit(db)
    check_binding(parent_binding)
    status, deadline, digest = child_row(db, child_binding, {"fault-evidenced", "fault-complete"})
    now_seconds = (lambda: int(time.time())) if now is None else (lambda: now)
    if deadline != child_binding["issued"] + ATTEMPT_SECONDS:
        raise ValueError("fault child ledger deadline differs from its admission")
    if status == "fault-evidenced" and now_seconds() >= deadline:
        raise ValueError("fault child expired before independent cleanup was recorded")
    private_directory(evidence_root)
    pending = evidence_root / ("." + child_binding["run_id"] + ".pending")
    final = evidence_root / parent_binding["run_id"]
    if not os.path.lexists(pending) and status == "fault-complete":
        private_directory(final)
        pending = final
    private_directory(pending)
    records = {name: read_bounded(pending / name, protected=True) for name in FILES}
    raw = records["report.json"]
    plan = records["plan.json"]
    plan_sig = records["plan.json.sig"]
    report_sig = records["report.json.sig"]
    absence_sig = read_bounded(receipt_signature)
    approved = verify_fault_plan(plan, plan_sig, owner_signers, parent_binding=parent_binding)
    if (encode(approved["child_binding"]) != encode(child_binding)
            or digest != hashlib.sha256(raw).hexdigest()
            or receipt != absence_record(child_binding, digest)):
        raise ValueError("independent receipt differs from the recorded child report")
    verify_authorized_fault_report(
        plan, plan_sig, owner_signers,
        raw, report_sig, controller_signers,
        receipt, absence_sig, observer_signers, parent_binding=parent_binding,
    )

    stored = pending / "absence.json"
    stored_signature = pending / "absence.json.sig"
    for path, data in ((stored_signature, absence_sig), (stored, receipt)):
        _install_receipt_file(path, data, evidence_root)
    if read_bounded(stored, protected=True) != receipt:
        raise ValueError("stored fault cleanup receipt changed")
    stored_absence_sig = read_bounded(stored_signature, protected=True)
    verify_authorized_fault_report(
        plan, plan_sig, owner_signers,
        raw, report_sig, controller_signers,
        receipt, stored_absence_sig, observer_signers, parent_binding=parent_binding,
    )
    if set(entry.name for entry in pending.iterdir()) != FILES | {stored.name, stored_signature.name}:
        raise ValueError("unexpected file in the fault evidence package")
    if status == "fault-evidenced":
        sync_directory(pending)
        updated = db.execute(
            """UPDATE attempts SET state='fault-complete' WHERE id=? AND binding=?
               AND state='fault-evidenced' AND evidence_sha256=? AND deadline=? AND deadline>?""",
            (child_binding["run_id"], encode(child_binding), digest, deadline, now_seconds()),
        )
        if updated.rowcount != 1:
            raise ValueError("fault attempt interrupted while recording independent cleanup")
    if pending != final:
        if os.path.lexists(final):
            raise ValueError("parent fault evidence already finalized")
        pending.rename(final)
    sync_directory(evidence_root)
    return final
