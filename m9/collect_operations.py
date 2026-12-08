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
    resource = commands.add_parser("resources")
    resource.add_argument("--component", choices=("kernel","broker","adapters","indexes","graph"), required=True)
    for flag in ("pid","start-ticks"):
        resource.add_argument("--"+flag, type=int, required=True)
    resource.add_argument("--directory", required=True)
    print(json.dumps(collect(p.parse_args()), sort_keys=True))


if __name__ == "__main__":
    main()
