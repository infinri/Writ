"""Protected controller entry point. Run under the owner-configured host supervisor."""
import argparse
import os
from pathlib import Path
import pwd
import stat
import time

import authority
from gate_evidence import check_binding, encode, parse
from guest_command import admitted_command
from host_adapter import check_backend, invoke

STATE = Path("/var/lib/writ-ci-host")
APPROVALS = Path("/var/lib/writ-ci-owner-approvals")
CONFIG = Path("/etc/writ-ci-host")
RECEIPTS = Path("/var/lib/writ-ci-observer/receipts")
MANIFEST = Path(__file__).with_name("required-results.json")
LIMIT = 65536
CONTROLLER_UID = 0


def bounded(path):
    with path.open("rb") as source:
        data = source.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("oversized controller record")
    return data


def ordinary_result(directory):
    return tuple(authority.read_evidence_record(directory / name, CONTROLLER_UID)
                 for name in ("result.json", "result.sig"))


def observer_receipt(directory, run_id):
    owner_uid = pwd.getpwnam("writ-ci-observer").pw_uid
    return tuple(authority.read_evidence_record(directory / (run_id + extension), owner_uid)
                 for extension in (".json", ".sig"))


def protected_facts(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("untrusted owner facts metadata")
        return parse(source.read(LIMIT + 1))


def owner_record_path(run_id, suffix):
    if len(run_id) != 64 or any(char not in "0123456789abcdef" for char in run_id):
        raise ValueError("invalid attempt ID")
    info = APPROVALS.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("owner approval directory is not private")
    return APPROVALS / (run_id + suffix)


def write_owner_record(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def consume_owner_approval(db, payload, signature, facts):
    # Create the protected witness only after the owner signature and the
    # exact issued record passed normal admission. A crash here refuses launch.
    record = parse(payload)
    check_binding(record)
    destination = owner_record_path(record["run_id"], ".approved")
    run_id = authority.consume(db, payload, signature, CONFIG / "owner.allowed", facts)
    try:
        write_owner_record(destination, encode(record))
    except OSError:
        authority.fail(db, run_id, "owner-approval-record-unavailable")
        raise
    return run_id


def verify_owner_launch(binding, deadline):
    run_id = binding["run_id"]
    approved = protected_facts(owner_record_path(run_id, ".approved"))
    if encode(approved) != encode(binding) or deadline != approved["issued"] + authority.ATTEMPT_SECONDS:
        raise ValueError("ledger launch differs from protected owner approval")


LAUNCH_CLAIM = b"launch claimed\n"

def claim_owner_launch(binding, deadline):
    verify_owner_launch(binding, deadline)
    run_id = binding["run_id"]
    write_owner_record(owner_record_path(run_id, ".launched"), LAUNCH_CLAIM)


def execute(db, run_id):
    check_backend()
    _, remaining = admitted_command(db, run_id, int(time.time()))
    try:
        invoke("execute-attempt", run_id, timeout=remaining)
        evidence_dir = STATE / "evidence" / run_id
        result, result_signature = ordinary_result(evidence_dir)
        authority.evidence(db, run_id, result, bounded(MANIFEST), result_signature, CONFIG / "controller.allowed")
        invoke("destroy-attempt", run_id)
        invoke("request-absence-observation", run_id)
        receipt, receipt_signature = observer_receipt(RECEIPTS, run_id)
        return authority.confirm_absence(db, run_id, receipt, receipt_signature, CONFIG / "observer.allowed")
    except BaseException:
        authority.fail(db, run_id, "execution-or-cleanup-failed")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("restart")
    commands.add_parser("issue")
    consume = commands.add_parser("consume")
    consume.add_argument("approval", type=Path)
    consume.add_argument("signature", type=Path)
    commands.add_parser("execute").add_argument("run_id")
    args = parser.parse_args()
    db = authority.open_ledger(STATE / "controller.sqlite")
    try:
        if args.operation == "restart":
            authority.reconcile_after_restart(db)
        elif args.operation == "execute":
            print(execute(db, args.run_id))
        else:
            # Trusted facts are supplied by the owner-side source resolver.
            facts = protected_facts(CONFIG / "current-facts.json")
            if args.operation == "issue":
                print(authority.issue(db, facts).decode("ascii"), end="")
            else:
                approval = authority.read_evidence_record(args.approval)
                signature = authority.read_evidence_record(args.signature)
                print(consume_owner_approval(db, approval, signature, facts))
    finally:
        db.close()


if __name__ == "__main__":
    main()
