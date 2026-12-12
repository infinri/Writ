"""Collect advisory measurements from installation-selected local owners."""
import argparse
from contextlib import closing
import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("invalid observation identifier")
    return value


def reference(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[a-z0-9][a-z0-9_-]{0,63}|sha256:[0-9a-f]{64})", value):
        raise ValueError("invalid observation reference")
    return value


def digest(value):
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    return "sha256:" + sha256(raw).hexdigest()


def connect(path, mode):
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("expected an installation-selected regular file")
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=1)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def publish_warnings(db, scope, subject, category, refs, now, valid_until):
    if valid_until <= now:
        raise ValueError("expired observation")
    subject = label(subject)
    refs = sorted({reference(item) for item in refs})
    stamp = digest([*scope, subject, category, refs])
    key = (*scope, subject, category)
    db.execute("DELETE FROM warning_item WHERE tenant=? AND project=? AND subject=? AND class=?", key)
    db.execute("INSERT OR REPLACE INTO warning_snapshot "
               "(tenant,project,subject,class,observed_at,valid_until,digest) VALUES(?,?,?,?,?,?,?)",
               (*key, now, valid_until, stamp))
    db.executemany("INSERT INTO warning_item VALUES(?,?,?,?,?,?)", ((*key, stamp, r) for r in refs))


def observed_time(value):
    parsed = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
    return int(parsed.timestamp())


def collect_audit(db, source, args, scope, now):
    source_id = label(args.source_generation)
    key = (*scope, source_id)
    cursor = db.execute("SELECT sequence,last_event FROM metric_cursor WHERE tenant=? AND project=? AND source=?",
                        key).fetchone()
    last = cursor[0] if cursor else 0
    projection = ("SELECT sequence,event_id,event_type,occurred_at,status,payload FROM audit_events "
                  "WHERE tenant=? AND project=? ")
    if cursor:
        anchor = source.execute(projection + "AND sequence=?", (*scope, last)).fetchone()
        if not anchor or digest(anchor) != cursor[1]:
            raise ValueError("audit source changed at previous checkpoint")
    rows = source.execute(projection + "AND sequence>? ORDER BY sequence LIMIT 501", (*scope, last)).fetchall()
    for row in rows[:500]:
        seq, event_id, kind, stamp, status, raw = row
        if seq != last + 1:
            raise ValueError("incomplete scoped audit sequence")
        occurred = observed_time(stamp)
        if occurred > now:
            raise ValueError("future audit observation")
        values = None
        if kind == "decision" and status in ("allow","deny","require_approval","invalid","unavailable"):
            data = json.loads(raw)
            duration = data.get("duration_us")
            if duration is not None and (type(duration) is not int or not 0 <= duration <= 2**53-1):
                raise ValueError("invalid measured duration")
            values = ("kernel", "decision", status in ("invalid","unavailable"), duration, None)
        elif ((kind in ("effect.receipt","effect.reconcile") and status in
               ("observed_success","observed_failure","unknown_reconcile")) or
              (kind == "effect.interrupted" and status == "dispatched")):
            outcome = "unknown_reconcile" if kind == "effect.interrupted" else status
            values = ("broker", "broker", outcome == "observed_failure", None, outcome)
            attempt = reference(json.loads(raw)["attempt_id"])
            if outcome == "unknown_reconcile":
                db.execute("INSERT OR IGNORE INTO unresolved_observation VALUES(?,?,?,?)", (*key, attempt))
            else:
                db.execute("DELETE FROM unresolved_observation WHERE tenant=? AND project=? AND source=? AND attempt=?",
                           (*key, attempt))
        if values and occurred > now-7*86400:
            component, kind, failed, duration, outcome = values
            db.execute("INSERT INTO metric_event VALUES(?,?,?,?,?,?,?,?,?)",
                       (*scope, component, event_id, occurred, kind, failed, duration, outcome))
        last = seq
    if rows:
        db.execute("INSERT OR REPLACE INTO metric_cursor VALUES(?,?,?,?,?)",
                   (*key, last, digest(rows[min(len(rows), 500)-1])))
    if len(rows) > 500:
        return {"through": last, "more": True}
    refs = db.execute("SELECT attempt FROM unresolved_observation WHERE tenant=? AND project=? AND source=?", key)
    publish_warnings(db, scope, args.subject, "unknown_effect", (r[0] for r in refs), now, args.valid_until)
    return {"through": last, "more": False}


def collect_resources(db, args, scope, now):
    component = args.component
    proc = Path("/proc") / str(args.pid)
    def process_start():
        return int((proc/"stat").read_text().rsplit(")", 1)[1].split()[19])
    if process_start() != args.start_ticks:
        raise ValueError("process identity changed")
    rss = int((proc/"statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    root = Path(args.directory)
    if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("expected a component-owned directory")
    seen = set()
    disk = 0
    def failed(error):
        raise error
    for _, _, files, fd in os.fwalk(root, onerror=failed, follow_symlinks=False):
        for name in [".", *files]:
            entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            inode = (entry.st_dev, entry.st_ino)
            if inode not in seen and (stat.S_ISREG(entry.st_mode) or stat.S_ISDIR(entry.st_mode)):
                seen.add(inode)
                disk += entry.st_blocks * 512
    if process_start() != args.start_ticks:
        raise ValueError("process identity changed")
    db.execute("INSERT OR REPLACE INTO resource_sample VALUES(?,?,?,?,?,?)",
               (*scope, component, now, rss, disk))
    return {"sampled_at": now, "rss_bytes": rss, "disk_bytes": disk}


def collect(args):
    scope = (label(args.tenant), label(args.project))
    now = int(time.time())
    with closing(connect(args.observer, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        identity = db.execute("SELECT identity,generation FROM installation_observer,pragma_application_id,"
                              "pragma_user_version,pragma_journal_mode WHERE single=1 AND application_id=1465012035 "
                              "AND user_version=1 AND journal_mode IN ('delete','truncate','persist')").fetchone()
        if identity != (label(args.owner), label(args.generation)):
            raise ValueError("observation owner changed")
        # Only best-effort telemetry expires here. The audit source and warning
        # reconciliation state remain under their own retention authorities.
        db.execute("DELETE FROM metric_event WHERE tenant=? AND project=? AND occurred_at<=?", (*scope, now-7*86400))
        db.execute("DELETE FROM resource_sample WHERE tenant=? AND project=? AND sampled_at<=?", (*scope, now-7*86400))
        if args.command == "posture":
            return collect_posture(db, args, scope, now)
        if args.command == "coverage":
            return collect_coverage(db, args, scope, now)
        if args.command == "resources":
            return collect_resources(db, args, scope, now)
        with closing(connect(args.source, "ro")) as source:
            source.execute("BEGIN")
            if args.command == "audit":
                return collect_audit(db, source, args, scope, now)
            row = source.execute("SELECT 1 FROM knowledge_publications,pragma_application_id "
                                 "WHERE tenant=? AND project=? AND application_id=1464553521", scope).fetchone()
            if not row:
                raise ValueError("knowledge publication unavailable")
            refs = source.execute("SELECT job FROM knowledge_stale_sources WHERE tenant=? AND project=?", scope)
            publish_warnings(db, scope, args.subject, "stale_index", (r[0] for r in refs), now, args.valid_until)
            return {"observed_at": now}


def pinned_observation(args):
    path = Path(args.source)
    if (not re.fullmatch(r"sha256:[0-9a-f]{64}", args.source_digest)
            or not path.is_absolute() or path.resolve(strict=True) != path):
        raise ValueError("invalid observation source")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("expected a regular observation source")
        raw = stream.read(1024 * 1024 + 1)
    stamp = "sha256:" + sha256(raw).hexdigest()
    if len(raw) > 1024 * 1024 or stamp != args.source_digest:
        raise ValueError("observation source differs")
    def unique(items):
        doc = dict(items)
        if len(doc) != len(items):
            raise ValueError("duplicate observation field")
        return doc
    return json.loads(raw, object_pairs_hook=unique), stamp


def collect_posture(db, args, scope, now):
    doc, stamp = pinned_observation(args)
    fields = {"contract", "installation", "tenant", "project", "observed_at", "valid_until",
              "selected_profile", "unverified_items", "key_expiry", "open_risk_acceptances"}
    if (type(doc) is not dict or set(doc) != fields or doc["contract"] != "writ-security-posture-observation/1"
            or (doc["tenant"], doc["project"]) != scope or doc["installation"] != label(args.installation)
            or type(doc["observed_at"]) is not int or type(doc["valid_until"]) is not int
            or not 0 <= doc["observed_at"] <= now < doc["valid_until"] <= 2**53-1
            or doc["selected_profile"] not in (None, "broker-enforced", "hook-integrated/advisory")):
        raise ValueError("invalid scoped posture observation")
    binding = (*scope, args.installation)
    previous = db.execute("SELECT observed_at, source_digest FROM security_posture WHERE tenant=? AND project=? AND installation=?", binding).fetchone()
    if previous and (doc["observed_at"] < previous[0] or doc["observed_at"] == previous[0] and stamp != previous[1]):
        raise ValueError("superseded or conflicting posture observation")
    rows = []
    categories = ("unverified_items", "key_expiry", "open_risk_acceptances")
    for category in categories:
        records = doc[category]
        if records is None:
            continue
        if type(records) is not list:
            raise ValueError("invalid posture items")
        seen = set()
        for record in records:
            expires = None
            if category == "key_expiry":
                if type(record) is not dict or set(record) != {"key_id", "expires"}:
                    raise ValueError("invalid public key metadata")
                ref, expires = record["key_id"], record["expires"]
                if (not isinstance(ref, str) or len(ref) > 64
                        or not re.fullmatch(r"(ingress|permit|acceptance-record|runner-attestation)/[a-z0-9._-]+", ref)
                        or not isinstance(expires, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", expires)):
                    raise ValueError("invalid key expiry")
                observed_time(expires)
            else:
                if not isinstance(record, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}|sha256:[0-9a-f]{64}", record):
                    raise ValueError("invalid posture reference")
                ref = record
            if ref in seen:
                raise ValueError("duplicate posture item")
            seen.add(ref)
            rows.append((*binding, stamp, category, ref, expires))
    db.execute("DELETE FROM security_posture_item WHERE tenant=? AND project=? AND installation=?", binding)
    db.executemany("INSERT INTO security_posture_item VALUES(?,?,?,?,?,?,?)", rows)
    db.execute("INSERT OR REPLACE INTO security_posture VALUES(?,?,?,?,?,?,?,?,?,?)",
               (*binding, doc["observed_at"], doc["valid_until"], stamp, doc["selected_profile"],
                *(doc[name] is not None for name in categories)))
    return {"observed_at": doc["observed_at"], "source_digest": stamp}

def collect_coverage(db, args, scope, now):
    """Ingest a locally selected, byte-pinned M5b host-coverage document under its evidence kind."""
    adapter = label(args.adapter)
    if args.valid_until <= now:
        raise ValueError("expired observation")
    doc, stamp = pinned_observation(args)
    def text(value, size):
        if not isinstance(value, str) or not 0 < len(value) <= size or not value.isprintable():
            raise ValueError("invalid coverage label")
        return value
    if (set(doc) != {"contract_version","host","host_version","environment","evidence_kind","rows"}
            or doc["contract_version"] != "writ-host-coverage/1"
            or doc["evidence_kind"] not in ("fixture", "observed") or type(doc["rows"]) is not list
            or not 1 <= len(doc["rows"]) <= 1024):
        raise ValueError("invalid coverage document")
    host, version, environment = text(doc["host"], 128), text(doc["host_version"], 256), text(doc["environment"], 256)
    seen = set()
    values = []
    for index, row in enumerate(doc["rows"]):
        if set(row) != {"event","tool_variant","capability","interceptor","can_observe","can_prevent","test_id"}:
            raise ValueError("invalid coverage row")
        event, tool = row["event"], row["tool_variant"]
        if event in ("before_tool", "after_tool", "permission_prompt"):
            if not isinstance(tool, dict) or set(tool) != {"name","variant"}:
                raise ValueError("missing tool variant")
            name, variant = text(tool["name"], 256), text(tool["variant"], 128)
        elif event in ("session_start","session_end","subagent_start","subagent_end") and tool is None:
            name = variant = None
        else:
            raise ValueError("invalid event")
        observe, prevent, interceptor = row["can_observe"], row["can_prevent"], row["interceptor"]
        if (type(observe) is not bool or type(prevent) is not bool or interceptor not in
                ("hook","permission_prompt","broker_effect_path","none") or interceptor == "none" and (observe or prevent)
                or event == "after_tool" and prevent):
            raise ValueError("invalid interception evidence")
        capability = None if row["capability"] is None else text(row["capability"],128)
        test = text(row["test_id"],128)
        identity = (capability,event,name,variant,interceptor,observe,prevent,test)
        if identity in seen:
            raise ValueError("duplicate coverage row")
        seen.add(identity)
        values.append((*scope, adapter, version, stamp, index, capability, event, name, variant, environment,
                       interceptor, observe, prevent, doc["evidence_kind"], test))
    db.execute("DELETE FROM adapter_coverage WHERE tenant=? AND project=? AND adapter=?", (*scope, adapter))
    db.executemany("INSERT INTO adapter_coverage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
    db.execute("INSERT OR REPLACE INTO observed_integrations VALUES(?,?,?,?,?,?,?,?)",
               (*scope, adapter, host, version, stamp, now, args.valid_until))
    return {"rows": len(values), "source_digest": stamp, "evidence_kind": doc["evidence_kind"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for option in ("observer","owner","generation","tenant","project"):
        p.add_argument("--"+option, required=True)
    commands = p.add_subparsers(dest="command", required=True)
    for command in ("audit","knowledge"):
        sub = commands.add_parser(command)
        for option in ("source","subject"):
            sub.add_argument("--"+option, required=True)
        sub.add_argument("--valid-until", type=int, required=True)
        if command == "audit":
            sub.add_argument("--source-generation", required=True)
    posture = commands.add_parser("posture")
    for field in ("installation", "source", "source-digest"):
        posture.add_argument("--"+field, required=True)
    coverage = commands.add_parser("coverage")
    for field in ("adapter", "source", "source-digest"):
        coverage.add_argument("--"+field, required=True)
    coverage.add_argument("--valid-until", type=int, required=True)
    resource = commands.add_parser("resources")
    resource.add_argument("--component", choices=("kernel","broker","adapters","indexes","graph"), required=True)
    for flag in ("pid","start-ticks"):
        resource.add_argument("--"+flag, type=int, required=True)
    resource.add_argument("--directory", required=True)
    print(json.dumps(collect(p.parse_args()), sort_keys=True))


if __name__ == "__main__":
    main()
