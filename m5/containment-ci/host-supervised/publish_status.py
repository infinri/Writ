"""Publish a qualified synthetic merge result from the protected ledger."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import re
import time
from pathlib import Path
import sqlite3

from authority import absence_record, verify_signature
from controller import CONFIG, MANIFEST, RECEIPTS, STATE, bounded, observer_receipt, ordinary_result
from fault_publication import verify_fault_publication
from gate_evidence import REPO, REF, check_binding, parse, validate
from publisher_identity import SLUG, GitHubError, api, app_jwt, identity

CONTEXT = "writ/isolated-containment"
LEDGER = Path("/var/lib/writ-ci-host/controller.sqlite")
REJECTED = {400, 401, 403, 404, 422}


def check_current(binding, request):
    pr = request("GET", f"/repos/{REPO}/pulls/{binding['pr']}", None)
    if (pr["state"] != "open" or pr["draft"] or pr["base"]["ref"] != REF.removeprefix("refs/heads/")
            or pr["base"]["repo"]["full_name"] != REPO or pr["head"]["repo"]["full_name"] != REPO
            or pr["base"]["sha"] != binding["base_sha"] or pr["head"]["sha"] != binding["head_sha"]
            or pr["merge_commit_sha"] != binding["source_sha"]):
        raise ValueError("PR changed since approval")
    check_commit(binding, request)


def check_commit(binding, request):
    commit = request("GET", f"/repos/{REPO}/commits/{binding['source_sha']}", None)
    if commit["sha"] != binding["source_sha"] or [p["sha"] for p in commit["parents"]] != [
        binding["base_sha"], binding["head_sha"]
    ]:
        raise ValueError("unexpected synthetic merge parents")


def matches(status, description, state):
    return (status["context"] == CONTEXT and status["state"] == state
            and status["description"] == description and status["creator"]["login"] == SLUG + "[bot]")


def current_status(request, sha, token):
    combined = request("GET", f"/repos/{REPO}/commits/{sha}/status?per_page=100", token)
    entries = [item for item in combined["statuses"] if item["context"] == CONTEXT]
    if len(entries) > 1:
        raise ValueError("ambiguous current containment status")
    return entries[0] if entries else None


@contextmanager
def status_token(jwt, app_id, request):
    app = identity(jwt, request)
    if app["app_id"] != app_id:
        raise ValueError("publisher differs from configured ruleset App")
    token = request("POST", f"/app/installations/{app['installation_id']}/access_tokens", jwt,
                    b'{"permissions":{"statuses":"write"}}')["token"]
    try:
        yield token
    finally:
        request("DELETE", "/installation/token", token)


def verify_qualification(binding, evidence_sha256):
    run_id = binding["run_id"]
    evidence_dir = STATE / "evidence" / run_id
    raw, signature = ordinary_result(evidence_dir)
    if hashlib.sha256(raw).hexdigest() != evidence_sha256:
        raise ValueError("publication evidence digest changed")
    verify_signature(CONFIG / "controller.allowed", signature,
                     raw, "controller", "writ-m5a12-results-v1")
    validate(raw, binding, bounded(MANIFEST))
    verify_absence(binding, evidence_sha256)
    verify_fault_publication(evidence_dir, CONFIG, binding, raw)


def verify_absence(binding, evidence_sha256):
    run_id = binding["run_id"]
    receipt, signature = observer_receipt(RECEIPTS, run_id)
    if receipt != absence_record(binding, evidence_sha256):
        raise ValueError("publication absence receipt differs from qualification")
    verify_signature(CONFIG / "observer.allowed", signature,
                     receipt, "observer", "writ-m5a12-absence-v1")


def status_result(binding, app_id, state):
    return {"sha": binding["source_sha"], "run_id": binding["run_id"], "app_id": app_id,
            "context": CONTEXT, "state": state}


def post_status(request, sha, token, description, state):
    body = json.dumps({"context": CONTEXT, "state": state, "description": description})
    return request("POST", f"/repos/{REPO}/statuses/{sha}", token, body)


def publish(db, run_id, jwt, app_id, *, state="success", request=api, clock=time.time):
    expected_attempt_state = {"pending": "admitted", "success": "eligible", "failure": "failed"}.get(state)
    if expected_attempt_state is None:
        raise ValueError("invalid publication state")
    if not re.fullmatch("[0-9a-f]{64}", run_id):
        raise ValueError("invalid attempt ID")
    db.execute("BEGIN IMMEDIATE")
    try:
        intent = db.execute("SELECT attempt_id, status FROM publication_intent").fetchone()
        if intent and intent != (run_id, state):
            raise ValueError("another status write requires reconciliation")
        row = db.execute(
            "SELECT binding, state, deadline, evidence_sha256 FROM attempts WHERE id=?", (run_id,)
        ).fetchone()
        if not row or row[1] != expected_attempt_state or (state != "failure" and clock() >= row[2]):
            raise ValueError("attempt is not eligible for publication")
        binding = parse(row[0])
        check_binding(binding)
        if binding["run_id"] != run_id:
            raise ValueError("ledger attempt mismatch")
        if state != "pending":
            pending = db.execute("SELECT 1 FROM pending_status WHERE attempt_id=?", (run_id,)).fetchone()
            if not pending:
                raise ValueError("attempt lacks pending acknowledgement")
        if state == "success":
            if not row[3]:
                raise ValueError("attempt lacks evidence")
            verify_qualification(binding, row[3])
        with status_token(jwt, app_id, request) as token:
            sha = binding["source_sha"]
            description = "M5a-12 " + run_id
            current = current_status(request, sha, token)
            check_current(binding, request)
            if state != "failure" and clock() >= row[2]:
                raise ValueError("qualification expired before publication")
            if current is None or not matches(current, description, state):
                if intent:
                    raise ValueError("previous status write is unresolved; inspect GitHub before resuming")
                if state != "pending" and (current is None or not matches(current, description, "pending")):
                    raise ValueError("remote pending status is missing or belongs to a different attempt")
                # Journal the write before sending it. An ambiguous outcome fences new admission.
                db.execute("INSERT INTO publication_intent VALUES (1, ?, ?)", (run_id, state))
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                live = db.execute("SELECT state, deadline FROM attempts WHERE id=?", (run_id,)).fetchone()
                if (not live or live[0] != expected_attempt_state
                        or (state != "failure" and clock() >= live[1])):
                    raise ValueError("attempt changed before status write")
                try:
                    status = post_status(request, sha, token, description, state)
                except GitHubError as error:
                    if error.status in REJECTED:
                        db.execute("DELETE FROM publication_intent WHERE attempt_id=? AND status=?",
                                   (run_id, state))
                        db.commit()
                    raise
                if not matches(status, description, state):
                    raise ValueError("unexpected publication response")
                current = current_status(request, sha, token)
                if current is None or not matches(current, description, state):
                    raise ValueError("status write has not been acknowledged by remote readback")
                check_current(binding, request)
        if state != "failure" and clock() >= row[2]:
            raise ValueError("qualification expired before acknowledgement")
        if state == "pending":
            db.execute("INSERT OR IGNORE INTO pending_status(attempt_id) VALUES (?)", (run_id,))
        elif state == "success":
            db.execute("UPDATE attempts SET state='published' WHERE id=?", (run_id,))
        db.execute("DELETE FROM publication_intent WHERE attempt_id=? AND status=?", (run_id, state))
        db.commit()
        return status_result(binding, app_id, state)
    except BaseException:
        db.rollback()
        raise


def recover(db, run_id, jwt, app_id, *, request=api):
    """Resolve the exact fenced write after independent watchdog cleanup."""
    if not re.fullmatch("[0-9a-f]{64}", run_id):
        raise ValueError("invalid attempt ID")
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute(
            """SELECT a.binding, a.state, a.evidence_sha256, i.status
                 FROM publication_intent i JOIN attempts a ON a.id=i.attempt_id
                WHERE a.id=?""", (run_id,)
        ).fetchone()
        if not row or row[1] != "failed" or row[3] not in {"pending", "success", "failure"}:
            raise ValueError("attempt lacks a recoverable publication intent and verified cleanup")
        binding = parse(row[0])
        check_binding(binding)
        if binding["run_id"] != run_id:
            raise ValueError("ledger attempt mismatch")
        verify_absence(binding, row[2])
        sha = binding["source_sha"]
        description = "M5a-12 " + run_id
        with status_token(jwt, app_id, request) as token:
            # A historical SHA may still carry this attempt's status after the
            # PR advances. Verify its original parents and only write failure.
            check_commit(binding, request)
            current = current_status(request, sha, token)
            if current is None or not matches(current, description, "failure"):
                predecessor = "pending" if row[3] == "failure" else row[3]
                if current is None or not matches(current, description, predecessor):
                    raise ValueError("remote write is still unconfirmed or belongs to another attempt")
                status = post_status(request, sha, token, description, "failure")
                if not matches(status, description, "failure"):
                    raise ValueError("unexpected recovery publication response")
                current = current_status(request, sha, token)
                if current is None or not matches(current, description, "failure"):
                    raise ValueError("recovery failure has not been acknowledged by remote readback")
        db.execute("DELETE FROM publication_intent WHERE attempt_id=? AND status=?", (run_id, row[3]))
        db.commit()
        return status_result(binding, app_id, "failure")
    except BaseException:
        db.rollback()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--state", choices=("pending", "success", "failure"), default="success")
    mode.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    db = sqlite3.connect(LEDGER.as_uri() + "?mode=rw", uri=True, isolation_level=None)
    try:
        app_id = int(Path("/etc/writ-ci-host/publisher-app-id").read_text())
        jwt = app_jwt(credentials)
        result = (recover(db, args.run_id, jwt, app_id) if args.recover
                  else publish(db, args.run_id, jwt, app_id, state=args.state))
        print(json.dumps(result))
    finally:
        db.close()


if __name__ == "__main__":
    main()
