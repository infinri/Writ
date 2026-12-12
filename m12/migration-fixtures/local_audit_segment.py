"""Close or reverify a private scoped audit segment on a stopped Writ ledger."""

import argparse
from contextlib import closing
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

from migration_plan import unique_fields
from stage_legacy_collision import stopped_writer
from sqlite_copy_archive import publish_private_archive
from sqlite_preflight import expected_schema, json_bytes, schema_objects

CONTRACT = "writ-local-approval-audit/1"
MAX_SEQUENCE = 2**63 - 1
WINDOW = 256
MAX_BYTES = 4 * 1024 * 1024
ZERO = "0" * 64
FIELDS = ("seq", "kind", "target_id", "tenant_id", "project_id", "actor_issuer", "actor_subject",
          "credential_id", "channel", "at", "challenge_id", "request_fingerprint", "policy_bundle_sha",
          "provenance_version", "ledger_seq")
WORKFLOW_FIELDS = ("seq", "tenant_id", "project_id", "workflow_id", "cause", "from_state", "to_state",
                   "revision", "receipt_id", "record_id")
ADMIN_FIELDS = ("seq", "operation", "tenant_id", "project_id", "target", "operator_id", "operator_issuer",
                "channel", "evidence_ref", "at")
DECISION_FIELDS = ("seq", "tenant_id", "project_id", "request_id", "verdict", "issuer", "subject",
                   "credential_id", "channel", "at", "challenge_id", "provenance_version", "grant_label")
DECISIONS = """(SELECT d.seq,r.tenant_id,r.project_id,d.request_id,d.verdict,d.issuer,d.subject,
                d.credential_id,d.channel,d.decided_at AS at,d.challenge_id,d.provenance_version,
                d.grant_label FROM approval_decisions d
                LEFT JOIN approval_requests r ON r.request_id=d.request_id)"""
# Generic historical refusals have no authenticated scope. Only the broker's
# atomically recorded companion can attribute one to a workflow attempt.
ATTEMPTS = """(SELECT a.seq,a.code,json_extract(m.value,'$.tenant_id') AS tenant_id,
    json_extract(m.value,'$.project_id') AS project_id,m.value AS attempt
    FROM audit_refusals a JOIN meta m ON m.key='workflow-transition-refusal-v1/'||a.seq)"""
STREAMS = {
    "approval": (CONTRACT, "approval_events", FIELDS),
    "decision": ("writ-local-human-decision-audit/1", DECISIONS, DECISION_FIELDS),
    "workflow": ("writ-local-workflow-audit/1", "workflow_events", WORKFLOW_FIELDS),
    "workflow-evidence": ("writ-local-workflow-evidence/1", "workflow_events", WORKFLOW_FIELDS),
    "workflow-attempt": ("writ-local-workflow-attempt/1", ATTEMPTS, ("seq","tenant_id","project_id","code","attempt")),
    "administration": ("writ-local-administration-audit/1", "admin_events", ADMIN_FIELDS),
}
TIME = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,9}))?Z")


def ordered_time(value):
    match = TIME.fullmatch(value)
    if not match:
        raise ValueError("unsupported audit event time")
    year, month, day, hour, minute, second = map(int, match.groups()[:6])
    # Writ uses a proleptic Gregorian calendar, including leap year 0000.
    date(year or 400, month, day)
    if hour >= 24 or minute >= 60 or second >= 60:
        raise ValueError("invalid audit event time")
    return year, month, day, hour, minute, second, int((match[7] or "").ljust(9, "0"))


def archive_path(directory, ledger_id, tenant, project, after, stream="approval"):
    scope = hashlib.sha256(json_bytes([STREAMS[stream][0], ledger_id, tenant, project])).hexdigest()
    return directory / f"{scope}-{after}.json"


def owned_path(path, private=False):
    metadata = path.stat(follow_symlinks=False)
    if metadata.st_uid != os.geteuid() or metadata.st_mode & (0o077 if private else 0o022):
        raise ValueError("insecure owner path")
    return metadata


def read_archive(path, pin):
    if not re.fullmatch(r"[0-9a-f]{64}", pin):
        raise ValueError("invalid retained segment commitment")
    directory = owned_path(path.parent, private=True)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as archive:
        info = os.fstat(archive.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size > MAX_BYTES):
            raise ValueError("invalid private segment")
        raw = archive.read(MAX_BYTES + 1)
        if (len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != pin
                or not os.path.samestat(info, path.lstat())
                or not os.path.samestat(directory, path.parent.lstat())):
            raise ValueError("segment differs from retained commitment")
    return raw, json.loads(raw)


def approval_links(db, event):
    seq = event["ledger_seq"]
    reference = None if seq is None else db.execute(
        "SELECT kind,reference FROM ledger_sequence WHERE seq=?", (seq,)).fetchone()
    if seq is not None and reference is None:
        raise ValueError("approval history has a missing ordering reference")
    event["ordering_sha256"] = None if reference is None else hashlib.sha256(
        json_bytes([seq, *reference])).hexdigest()


def decision_links(db, event):
    # The request owns the decision's scope. The consuming ceremony and its
    # unique ordering reference must independently identify the same decision.
    challenge = event["challenge_id"]
    operation = {"approved": "approve", "denied": "deny"}[event["verdict"]]
    signature = tuple(event[k] for k in ("tenant_id", "project_id", "issuer", "subject", "request_id"))
    if db.execute("""SELECT tenant_id,project_id,issuer,subject,target_id FROM challenges
            WHERE challenge_id=? AND operation=? AND status='consumed'""",
            (challenge, operation)).fetchone() != signature:
        raise ValueError("decision differs from its scoped consumed challenge")
    order = db.execute("SELECT seq FROM ledger_sequence WHERE kind='decision' AND reference=? LIMIT 2",
                       (challenge,)).fetchall()
    if len(order) != 1:
        raise ValueError("decision has an ambiguous ordering reference")
    event["ledger_seq"] = order[0][0]
    approval_links(db, event)
    grant = db.execute("SELECT label,challenge_id FROM approval_grants WHERE request_id=?",
                       (event["request_id"],)).fetchone()
    expected_grant = (event["grant_label"], challenge) if operation == "approve" else None
    if grant != expected_grant or (operation == "deny" and event["grant_label"] is not None):
        raise ValueError("decision differs from its issued grant")


def workflow_links(db, event):
    # Only a promotion receipt identifies the original request in the authoritative ledger.
    # The event has no recorded time or ledger_sequence FK, including after an upgrade.
    event.update(at=None, ledger_seq=None, promotion_receipt=None, consumed_record=None)
    if event["cause"] != "promote":
        if event["receipt_id"] is not None or event["record_id"] is not None:
            raise ValueError("unexpected workflow event references")
        return
    if event["receipt_id"] is None:
        if event["record_id"] is not None:
            raise ValueError("consumed record without an identifiable promotion receipt")
        return
    receipt = db.execute("""SELECT idempotency_key,fingerprint FROM promotion_receipts
        WHERE receipt_id=? AND tenant_id=? AND project_id=? AND workflow_id=? AND revision=?""",
        tuple(event[k] for k in ("receipt_id", "tenant_id", "project_id", "workflow_id", "revision"))).fetchone()
    if receipt is None or not re.fullmatch(r"sha256:[0-9a-f]{64}", receipt[1]):
        raise ValueError("workflow promotion has no matching scoped receipt")
    event["promotion_receipt"] = {"idempotency_key": receipt[0], "request_fingerprint": receipt[1]}
    if event["record_id"] is not None:
        if db.execute("""SELECT 1 FROM consumed_records
            WHERE acceptance_record_id=? AND tenant_id=? AND idempotency_key=?""",
            (event["record_id"], event["tenant_id"], receipt[0])).fetchone() != (1,):
            raise ValueError("workflow promotion has no matching consumed record")
        event["consumed_record"] = event["record_id"]


def workflow_evidence(db, event):
    workflow_links(db, event)
    event.update(attestations=[], signoffs=[], authorization=None)
    receipt = event["promotion_receipt"]
    if receipt is None:
        return
    tenant, key = event["tenant_id"], receipt["idempotency_key"]
    # Consumption and the scoped receipt commit in the same ledger transaction.
    attestations = db.execute("""SELECT attestation_id,acceptance_record_id FROM consumed_attestations
        WHERE tenant_id=? AND idempotency_key=? ORDER BY attestation_id LIMIT 257""",(tenant,key)).fetchall()
    signoffs = db.execute("""SELECT c.signoff_id,s.criterion_id,s.tenant_id,s.project_id,s.workflow_id,s.from_state,
        s.to_state,s.acceptance_record_id,s.state_revision FROM consumed_signoffs c
        LEFT JOIN signoffs s USING(signoff_id) WHERE c.tenant_id=? AND c.idempotency_key=?
        ORDER BY c.signoff_id LIMIT 257""",(tenant,key)).fetchall()
    if len(attestations)>256 or len(signoffs)>256:
        raise ValueError("workflow evidence exceeds the bounded projection")
    for attestation, record in attestations:
        if record != event["consumed_record"] or record is None:
            raise ValueError("attestation belongs to another promotion record")
        event["attestations"].append(attestation)
    binding = (tenant,event["project_id"],event["workflow_id"],event["from_state"],event["to_state"],
               event["consumed_record"],event["revision"]-1)
    for signoff, criterion, *actual in signoffs:
        if tuple(actual) != binding or criterion is None or event["consumed_record"] is None:
            raise ValueError("human signoff differs from its consumed promotion")
        event["signoffs"].append({"signoff":signoff,"criterion":criterion})
    row = db.execute("SELECT value FROM meta WHERE key=?", (
        "workflow-promotion-audit-v1/" + event["receipt_id"],)).fetchone()
    if row is None:
        return
    audit = json.loads(row[0], object_pairs_hook=unique_fields)
    expected = {"tenant":tenant, "project":event["project_id"], "workflow":event["workflow_id"],
                "fingerprint":receipt["request_fingerprint"], "record":event["consumed_record"]}
    if (not isinstance(audit, dict) or audit.keys() != expected.keys() | {"authorization_policy","grant_sha256","criteria"}
            or any(audit[k] != v for k,v in expected.items())):
        raise ValueError("promotion audit differs from its scoped receipt")
    digest = r"sha256:[0-9a-f]{64}"
    if (not re.fullmatch(digest,audit["authorization_policy"])
            or audit["grant_sha256"] is not None and not re.fullmatch(digest,audit["grant_sha256"])):
        raise ValueError("invalid promotion decision references")
    criteria = audit["criteria"]
    if not isinstance(criteria,list) or len({c["criterion"] for c in criteria}) != len(criteria):
        raise ValueError("invalid promotion criteria")
    for criterion in criteria:
        if (set(criterion) != {"criterion","evaluation","evaluator","reported_mandatory","reported_result",
                               "trust","attestation","signoff","resolved_evidence"}
                or criterion["trust"] not in {"M","E","H","MA","U"}
                or criterion["reported_result"] not in {"pass","fail","unknown","stale","waived"}
                or type(criterion["reported_mandatory"]) is not bool
                or not isinstance(criterion["resolved_evidence"],list)
                or any(not re.fullmatch(digest,d) for d in criterion["resolved_evidence"])
                or not all(isinstance(criterion[k],str) for k in ("criterion","evaluation","evaluator"))):
            raise ValueError("invalid promotion criterion")
    if (sorted(c["attestation"] for c in criteria if c["attestation"] is not None) != event["attestations"]
            or sorted((c["signoff"],c["criterion"]) for c in criteria if c["signoff"] is not None)
            != sorted((s["signoff"],s["criterion"]) for s in event["signoffs"])):
        raise ValueError("promotion criteria differ from consumed evidence")
    event["authorization"] = {k:audit[k] for k in ("authorization_policy","grant_sha256","criteria")}



def attempt_facts(db, event):
    # Every value is an owner fact about this attempt. No request payload,
    # bearer material or evaluator free text is part of this projection.
    facts = json.loads(event.pop("attempt"))
    code = event.pop("code")
    if (not isinstance(facts,dict)
            or set(facts) != {"tenant_id","project_id","workflow_id","revision","from_state","to_state","decision_status",
                              "decision_reason","record_id","grant_presented","outcome","request_fingerprint","request_id"}
            or (facts["tenant_id"],facts["project_id"]) != (event["tenant_id"],event["project_id"])
            or type(facts["revision"]) is not int or not 0 <= facts["revision"] <= 2**53-1
            or type(facts["grant_presented"]) is not bool
            or facts["outcome"] not in {"refused","unknown"}
            or facts["decision_status"] not in {None,"allow","require_approval","deny","unavailable","invalid"}
            or (facts["decision_status"] is None) != (facts["decision_reason"] is None)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}",facts["request_fingerprint"])
            or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}",code)):
        raise ValueError("invalid recorded workflow attempt")
    # Request identifiers may contain arbitrary human text. The management audit
    # replica displays only its existing bounded token alphabet; the original
    # sealed request remains attributable by its complete D-012 fingerprint.
    if facts["request_id"] is not None:
        if not isinstance(facts["request_id"], str) or not 1 <= len(facts["request_id"]) <= 128:
            raise ValueError("invalid recorded request id")
        if not re.fullmatch(r"[A-Za-z0-9._:-]+", facts["request_id"]):
            facts["request_id"] = None
    for field in ("workflow_id","from_state","to_state","decision_reason","record_id"):
        if facts[field] is None and field != "workflow_id":
            continue
        if not isinstance(facts[field],str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}",facts[field]):
            raise ValueError("invalid recorded workflow reference")
    event.update(facts, refusal_code=code, at=None)


def admin_links(db, event):
    # Most admin rows have no global sequence. Managed evaluator publications can
    # explicitly embed it in their owner-issued target (workflow.rs::registry_audit).
    event.update(ledger_seq=None, ordering_sha256=None)
    prefix = f"evaluator-publication:{event['tenant_id']}/{event['project_id']}/"
    if (event["operation"] not in ("register_evaluator", "revoke_evaluator")
            or not event["target"].startswith(prefix)):
        return
    parts = event["target"][len(prefix):].split("/")
    if len(parts) != 6:
        raise ValueError("malformed evaluator publication target")
    if "~" not in parts[2]:
        return
    digest = r"sha256:[0-9a-f]{64}"
    match = re.fullmatch(rf"({digest})~({digest})~([1-9][0-9]{{0,18}})", parts[2])
    if (not match or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", parts[0])
            or not re.fullmatch(r"[1-9][0-9]{0,18}", parts[1])
            or any(not re.fullmatch(digest, part) for part in parts[3:])):
        raise ValueError("invalid managed evaluator publication reference")
    seq = int(match[3])
    if seq > MAX_SEQUENCE or db.execute(
            "SELECT 1 FROM ledger_sequence WHERE seq=? AND kind='administration' AND reference=?",
            (seq, event["target"])).fetchone() != (1,):
        raise ValueError("missing managed evaluator ordering reference")
    event.update(ledger_seq=seq, ordering_sha256=hashlib.sha256(
        json_bytes([seq, "administration", event["target"]])).hexdigest())


def materialize(db, ledger_id, tenant, project, after, through, previous, stream="approval"):
    if (type(after) is not int or type(through) is not int or not 0 <= after < through <= MAX_SEQUENCE
            or through - after > WINDOW or not re.fullmatch(r"[0-9a-f]{64}", previous)):
        raise ValueError("invalid closed event range")
    contract, table, fields = STREAMS[stream]
    high = db.execute(f"SELECT max(seq) FROM {table}").fetchone()[0]
    if high is None or through > high:
        raise ValueError("requested range exceeds durable history")
    if stream == "decision" and db.execute(
            f"SELECT 1 FROM {table} WHERE seq>? AND seq<=? AND tenant_id IS NULL LIMIT 1",
            (after, through)).fetchone():
        raise ValueError("decision range has an unscoped request")
    # Both the interval and the scoped selection apply before reading event content.
    rows = db.execute(f"""SELECT {','.join(fields)} FROM {table}
        WHERE seq>? AND seq<=? AND tenant_id=? AND project_id=? ORDER BY seq""",
        (after, through, tenant, project))
    links = {"approval": approval_links, "workflow": workflow_links, "workflow-evidence": workflow_evidence, "workflow-attempt": attempt_facts, "administration": admin_links,
             "decision": decision_links}[stream]
    events = []
    latest = None
    used = 0
    for row in rows:
        event = dict(zip(fields, row, strict=True))
        links(db, event)
        if event["at"] is not None:
            instant = ordered_time(event["at"])
            if latest is None or instant > latest[0]:
                latest = instant, event["at"]
        used += len(json_bytes(event))
        if used > MAX_BYTES:
            raise ValueError("approval segment exceeds byte limit")
        events.append(event)
    value = {"contract": contract, "ledger_id": ledger_id, "tenant": tenant, "project": project,
             "after": after, "through": through, "previous_sha256": previous,
             "latest_event_at": latest[1] if latest else None, "events": events}
    raw = json_bytes(value) + b"\n"
    if len(raw) > MAX_BYTES:
        raise ValueError("approval segment exceeds byte limit")
    return raw


def check_prior(db, directory, ledger_id, tenant, project, after, prior_after, pin, stream="approval"):
    if after == 0:
        if prior_after is not None or pin != ZERO:
            raise ValueError("invalid genesis predecessor")
        return
    if type(prior_after) is not int or not 0 <= prior_after < after:
        raise ValueError("missing prior approval segment")
    path = archive_path(directory, ledger_id, tenant, project, prior_after, stream)
    raw, prior = read_archive(path, pin)
    if raw != materialize(db, ledger_id, tenant, project, prior_after, after, prior["previous_sha256"], stream):
        raise ValueError("predecessor no longer matches the approved ledger scope and history")


def source_view(source):
    # Do not make an empty WAL/SHM on a clean stopped store. As with the native
    # stopped-ledger lookup, never use immutable mode when committed WAL may exist.
    journals = []
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            info = owned_path(Path(str(source) + suffix))
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("ambiguous ledger sidecar")
        journals.append(suffix)
    with source.open("rb") as stream:
        header = stream.read(20)
    if header[:16] != b"SQLite format 3\x00" or header[18:] != b"\x02\x02":
        raise ValueError("expected a WAL ledger")
    return ("?mode=ro", "wal") if journals else ("?immutable=1&mode=ro", "delete")


def run(args):
    stream = getattr(args, "stream", "approval")
    table = STREAMS[stream][1]
    if (not re.fullmatch(r"[0-9a-f]{32}", args.ledger_id) or any(
            not scope or scope == "*" or len(scope.encode("utf-8")) > 1024
            for scope in (args.tenant, args.project))):
        raise ValueError("invalid ledger identity or project")
    directory = args.archive_dir
    if not stat.S_ISDIR(owned_path(directory, private=True).st_mode):
        raise ValueError("private owner archive directory required")
    with stopped_writer(args.source) as (source, verify_source):
        for path in (source.parent, source, Path(str(source) + ".owner")):
            owned_path(path)
        suffix, journal_mode = source_view(source)
        with closing(sqlite3.connect(source.as_uri() + suffix, uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES)
            db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            db.execute("BEGIN")
            version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            epoch = db.execute("SELECT value FROM meta WHERE key='owner_epoch'").fetchone()
            if (epoch is None or not re.fullmatch(r"[0-9]{1,20}", epoch[0]) or int(epoch[0]) >= 1 << 64):
                raise ValueError("invalid ledger owner epoch")
            if (version is None or version[0] not in ("writ-ledger-6", "writ-ledger-7")
                    or schema_objects(db) != expected_schema(version[0])
                    or db.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone() != (args.ledger_id,)
                    or db.execute("PRAGMA journal_mode").fetchone() != (journal_mode,)):
                raise ValueError("ledger schema, identity or journal mode differs")
            if (not 0 < args.scope_event <= MAX_SEQUENCE or db.execute(
                    f"SELECT 1 FROM {table} WHERE seq=? AND tenant_id=? AND project_id=?",
                    (args.scope_event, args.tenant, args.project)).fetchone() != (1,)):
                raise ValueError("scope does not match retained stream event")
            check_prior(db, directory, args.ledger_id, args.tenant, args.project,
                        args.after, args.previous_after, args.previous_sha256, stream)
            raw = materialize(db, args.ledger_id, args.tenant, args.project, args.after, args.through,
                              args.previous_sha256, stream)
            path = archive_path(directory, args.ledger_id, args.tenant, args.project, args.after, stream)
            verify_source()
            if args.mode == "verify":
                archived, _ = read_archive(path, args.sha256)
                if archived != raw:
                    raise ValueError("closed approval segment differs from its source")
                digest = args.sha256
            else:
                digest = publish_private_archive(path, lambda stream: stream.write(raw))
            verify_source()
            return {**({"stream": stream} if stream != "approval" else {}), "ledger_id": args.ledger_id, "tenant": args.tenant, "project": args.project,
                    "after": args.after, "through": args.through, "sha256": digest}


def project_workflow(args):
    """Project only the public transition fields of an independently pinned workflow segment."""
    stream = getattr(args,"stream","workflow")
    path = archive_path(args.archive_dir, args.ledger_id, args.tenant, args.project, args.after, stream)
    _, segment = read_archive(path, args.sha256)
    expected = {"contract": STREAMS[stream][0], "ledger_id": args.ledger_id, "tenant": args.tenant,
                "project": args.project, "after": args.after}
    if any(segment.get(key) != value for key, value in expected.items()):
        raise ValueError("workflow segment binding differs")
    through = segment["through"]
    if not 0 <= args.after < through <= MAX_SEQUENCE or through - args.after > WINDOW:
        raise ValueError("invalid workflow archive range")
    replica = args.replica
    if not replica.is_absolute() or not stat.S_ISREG(owned_path(replica).st_mode):
        raise ValueError("expected an existing replica under the audit owner's control")
    owned_path(replica.parent, private=True)
    with closing(sqlite3.connect(replica.as_uri() + "?mode=rw", uri=True, timeout=1)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT ledger_id FROM audit_workflow_source WHERE single=1").fetchone() != (args.ledger_id,):
            raise ValueError("workflow ledger differs from the audit owner's binding")
        last = args.after
        columns = "ledger_id,workflow_id,cause,previous_state,next_state,revision,receipt_id,consumed_record,fingerprint,archive_sha256"
        for event in segment["events"]:
            sequence = event["seq"]
            if stream == "workflow-attempt":
                if (not last < sequence <= through or event["tenant_id"] != args.tenant or event["project_id"] != args.project):
                    raise ValueError("invalid scoped workflow attempt")
                identity = (args.tenant,args.project,sequence)
                payload = json_bytes(event).decode()
                existing = db.execute("""SELECT ledger_id,facts FROM audit_workflow_attempts
                    WHERE tenant=? AND project=? AND sequence=?""",identity).fetchone()
                if existing is None:
                    db.execute("INSERT INTO audit_workflow_attempts VALUES(?,?,?,?,?,?)",
                               (*identity,args.ledger_id,payload,args.sha256))
                elif existing != (args.ledger_id,payload):
                    raise ValueError("workflow attempt conflicts with the recorded archive")
                last = sequence
                continue
            if (not last < sequence <= through or event["tenant_id"] != args.tenant
                    or event["project_id"] != args.project or event["consumed_record"] != event["record_id"]):
                raise ValueError("invalid scoped workflow event")
            receipt = event["promotion_receipt"]
            if ((event["receipt_id"] is None) != (receipt is None)
                    or (receipt is None and event["consumed_record"] is not None)):
                raise ValueError("inconsistent recorded promotion")
            identity = args.tenant, args.project, sequence
            facts = (args.ledger_id, event["workflow_id"], event["cause"], event["from_state"], event["to_state"],
                     event["revision"], event["receipt_id"], event["consumed_record"],
                     receipt["request_fingerprint"] if receipt else None, args.sha256)
            prior = db.execute(f"SELECT {columns} FROM audit_workflow_events WHERE tenant=? AND project=? AND sequence=?",
                               identity).fetchone()
            if prior is None:
                db.execute(f"INSERT INTO audit_workflow_events(tenant,project,sequence,{columns}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (*identity, *facts))
            elif prior[:-1] != facts[:-1]:
                raise ValueError("workflow event conflicts with a previously projected archive")
            if stream == "workflow-evidence":
                attested = json_bytes(event["attestations"]).decode()
                signed = json_bytes(event["signoffs"]).decode()
                authorization = json_bytes(event["authorization"]).decode()
                existing = db.execute("""SELECT attestations,signoffs,authorization FROM audit_workflow_proofs
                    WHERE tenant=? AND project=? AND sequence=?""",identity).fetchone()
                if existing is None:
                    db.execute("INSERT INTO audit_workflow_proofs VALUES(?,?,?,?,?,?,?)",
                               (*identity,attested,signed,args.sha256,authorization))
                elif existing != (attested,signed,authorization):
                    raise ValueError("conflicting consumed workflow evidence")
            last = sequence
    return {"ledger_id":args.ledger_id, "tenant":args.tenant, "project":args.project,
            "through":through, "sha256":args.sha256, "projected":len(segment["events"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parsers = parser.add_subparsers(dest="mode", required=True)
    for mode in ("close", "verify"):
        command = parsers.add_parser(mode)
        command.add_argument("--stream", choices=STREAMS, default="approval")
        for arg in ("source", "archive-dir"):
            command.add_argument("--" + arg, required=True, type=Path)
        for arg in ("ledger-id", "tenant", "project"):
            command.add_argument("--" + arg, required=True)
        for arg in ("after", "through", "scope-event"):
            command.add_argument("--" + arg, required=True, type=int)
        command.add_argument("--previous-after", type=int)
        command.add_argument("--previous-sha256", default=ZERO)
        if mode == "verify":
            command.add_argument("--sha256", required=True)
    projection = parsers.add_parser("project-workflow", help="import an owner-pinned workflow archive into the scoped audit replica")
    projection.add_argument("--stream", choices=("workflow","workflow-evidence","workflow-attempt"), default="workflow")
    for key in ("archive-dir","replica"):
        projection.add_argument("--"+key, type=Path, required=True)
    for key in ("ledger-id","tenant","project","sha256"):
        projection.add_argument("--"+key, required=True)
    projection.add_argument("--after",type=int,required=True)
    args = parser.parse_args()
    try:
        result = project_workflow(args) if args.mode == "project-workflow" else run(args)
        print(json.dumps(result, sort_keys=True))
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, OverflowError, RecursionError):
        sys.exit(f"private {args.stream} segment unavailable")


if __name__ == "__main__":
    main()
