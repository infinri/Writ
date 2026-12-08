"""Apply signed hold changes and compact closed transient verifier-state ranges."""

import argparse
import calendar
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from local_audit_segment import (MAX_BYTES, WINDOW, ordered_time, owned_path, source_view,
                                 stopped_writer)
from migration_plan import unique_fields
from sqlite_preflight import expected_schema, json_bytes, schema_objects


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def bounded_file(path, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "oversize input")
    return raw


def field_digest(row):
    # Preserve BLOB domain separately from SQL text/NULL. No credential or
    # verifier payload leaves the private ledger in the signed statement.
    fields = [[key, {"blob_sha256": sha(value)} if isinstance(value, bytes) else value]
              for key, value in row.items()]
    return sha(json_bytes(fields))


def verify(der, message, signature):
    with TemporaryDirectory() as directory:
        key, body, sig = [Path(directory) / name for name in ("key", "message", "signature")]
        key.write_bytes(der)
        body.write_bytes(message)
        sig.write_bytes(signature)
        subprocess.run(["/usr/bin/openssl", "pkeyutl", "-provider", "default", "-verify", "-rawin", "-pubin",
                        "-keyform", "DER", "-inkey", key, "-in", body, "-sigfile", sig], check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={"OPENSSL_CONF": "/dev/null", "PATH": "/usr/bin:/bin"})


def profile_for(args):
    raw = bounded_file(args.profile, 8192)
    pin = sha(raw)
    require(pin == args.profile_sha256, "profile differs from expected pin")
    p = json.loads(raw, object_pairs_hook=unique_fields)
    require(set(p) == {"contract", "ledger_id", "tenant", "project", "policy", "retention_days",
                       "hold_public_der", "tombstone_public_der"} and
            p["contract"] == "writ-local-ceremony-retention/1" and
            re.fullmatch("[0-9a-f]{32}", p["ledger_id"]) and
            all(isinstance(p[k], str) and 0 < len(p[k].encode()) <= 1024 for k in ("tenant", "project", "policy")) and
            type(p["retention_days"]) is int and p["retention_days"] >= 365, "unrecognized local retention policy")
    keys = {}
    for role in ("hold", "tombstone"):
        encoded = p[role+"_public_der"]
        require(re.fullmatch("302a300506032b6570032100[0-9a-f]{64}", encoded), "invalid Ed25519 public key")
        keys[role] = bytes.fromhex(encoded)
    require(keys["hold"] != keys["tombstone"], "independent role keys required")
    return p, pin, keys


def get_meta(db, key):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(db, key, value):
    db.execute("""INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
               (key, value))


def change_hold(db, prefix, pin, args, keys):
    require(args.case and len(args.case.encode()) <= 128 and args.revision is not None and args.revision >= 0
            and args.action in ("place", "release"), "invalid signed hold request")
    head = int(get_meta(db, prefix + "/revision") or "0")
    active = args.action == "place"
    case = prefix + "/case/" + sha(args.case.encode())
    receipt = prefix + "/change/" + str(args.revision + 1)
    body = json_bytes({"contract": "writ-local-hold-change/1", "profile": pin, "case": args.case,
                       "prior": args.revision, "action": args.action})
    if args.mode == "prepare-hold":
        require(head == args.revision and (get_meta(db, case) == "active") != active, "stale hold change")
        return body
    sig = bounded_file(args.signature, 64)
    verify(keys["hold"], body, sig)
    evidence = json_bytes({"message": body.decode(), "signature": sig.hex()}).decode()
    prior = get_meta(db, receipt)
    if prior is not None:
        require(prior == evidence, "conflicting hold receipt")
        return body
    require(head == args.revision and (get_meta(db, case) == "active") != active, "stale hold change")
    db.execute("INSERT INTO meta VALUES (?,?)", (receipt, evidence))
    set_meta(db, prefix+"/revision", str(head + 1))
    set_meta(db, case, "active" if active else "released")
    return body


def candidates(db, p, kind, low, high):
    if kind == "challenge":
        fields = "c.*"
        source = "challenges c"
        ident = "c.challenge_id"
    else:
        fields = "r.*"
        # Historical bootstrap rows have no scoped owner. Only a real consumed
        # registration-start ceremony can supply the authenticated source scope.
        source = """registrations r JOIN challenges c ON c.challenge_id=r.started_by
                    AND c.status='consumed' AND c.operation='registration_start'"""
        ident = "r.registration_id"
    # Use the native TEXT identifier range for both historical and new ledgers.
    rows = db.execute(f"""SELECT {fields} FROM {source} WHERE c.tenant_id=? AND c.project_id=?
                      AND {ident}>? AND {ident}<=? ORDER BY {ident} LIMIT ?""",
                      (p["tenant"], p["project"], low, high, WINDOW+1))
    names = [s[0] for s in rows.description]
    used = 0
    count = 0
    for record in rows:
        row = dict(zip(names, record, strict=True))
        count += 1
        size = sum(len(value) for value in record if isinstance(value, (bytes, str)))
        used += size
        require(count <= WINDOW and used <= MAX_BYTES, "range exceeds closure budget")
        expected = "refused" if kind == "challenge" else "issued"
        require(row["status"] == expected, "range contains live or replay-dependent evidence")
        if kind == "challenge":
            require(row["refusal_code"] != "GRANT_REF_IN_USE" and db.execute("""
                SELECT 1 FROM approval_events WHERE challenge_id=?1
                UNION ALL SELECT 1 FROM approval_decisions WHERE challenge_id=?1
                UNION ALL SELECT 1 FROM approval_grants WHERE challenge_id=?1
                UNION ALL SELECT 1 FROM revocations WHERE challenge_id=?1
                UNION ALL SELECT 1 FROM signoffs WHERE challenge_id=?1
                UNION ALL SELECT 1 FROM registrations WHERE started_by=?1 OR consumed_by=?1
                LIMIT 1""", (row["challenge_id"],)).fetchone() is None,
                    "challenge has retained owner evidence")
        source_id = row["challenge_id"] if kind == "challenge" else row["registration_id"]
        yield source_id, row


def expire_read_session_denials(db, p, prefix, pin, args, keys):
    require((p["tenant"], p["project"]) == ("*", "*"), "global read-session policy required")
    require(all(isinstance(n, str) and re.fullmatch(r"0|[1-9][0-9]{0,18}", n)
                for n in (args.after, args.through)), "invalid refusal range")
    low, high = int(args.after), int(args.through)
    require(0 < high - low <= WINDOW and high < 2**63, "range exceeds closure budget")
    namespace = "read-session-begin-denial-v1/"
    slot = prefix + "/tombstone/" + sha(json_bytes([args.stream, args.after, args.through]))
    rows = db.execute("""SELECT a.seq,a.code,m.value,f.audit_seq FROM audit_refusals a
                        LEFT JOIN meta m ON m.key=?||a.seq
                        LEFT JOIN failure_records f ON f.audit_seq=a.seq
                        WHERE a.seq>? AND a.seq<=? ORDER BY a.seq""", (namespace, low, high)).fetchall()
    stored = get_meta(db, slot)
    if stored is not None:
        receipt = json.loads(stored)
        body = receipt["message"].encode()
        signed = json.loads(body)
        require(not rows and signed["profile"] == pin and signed["stream"] == args.stream
                and signed["after"] == low and signed["through"] == high, "tombstone residual differs")
        sig = bytes.fromhex(receipt["signature"])
        verify(keys["tombstone"], body, sig)
        if args.mode == "compact":
            require(sig == bounded_file(args.signature, 64), "signature differs")
        return json_bytes(receipt) if args.mode == "read-tombstone" else body
    require(args.mode != "read-tombstone" and len(rows) == high - low, "incomplete refusal range")
    held = db.execute("SELECT 1 FROM meta WHERE key GLOB ? AND value='active' LIMIT 1",
                      (prefix + "/case/*",)).fetchone()
    require(held is None, "global read-session scope held")
    floor = db.execute("SELECT floor_s,floor_ns FROM time_floor WHERE id=1").fetchone()
    require(floor is not None, "no persisted trusted floor")
    for seq, code, observed, failure in rows:
        require(failure is None and code == "PERMISSION_MISSING" and isinstance(observed, str),
                "range includes unbound or protected denial")
        *parts, ns = ordered_time(observed)
        seconds = calendar.timegm(tuple(parts) + (0, 0, 0))
        require(floor >= (seconds + p["retention_days"] * 86400, ns), "inside minimum retention")
    body = json_bytes({"contract": "writ-global-login-denial-tombstone/1", "profile": pin,
                       "hold_revision": int(get_meta(db, prefix + "/revision") or "0"),
                       "stream": args.stream, "after": low, "through": high,
                       "code": "PERMISSION_MISSING", "rows_sha256": sha(json_bytes(rows))})
    if args.mode == "prepare":
        return body
    sig = bounded_file(args.signature, 64)
    verify(keys["tombstone"], body, sig)
    db.executemany("DELETE FROM meta WHERE key=?", ((namespace + str(row[0]),) for row in rows))
    deleted = db.execute("DELETE FROM audit_refusals WHERE seq>? AND seq<=?", (low, high))
    require(deleted.rowcount == high - low, "owner range changed")
    total = int(get_meta(db, namespace + "expired-total") or "0")
    set_meta(db, namespace + "expired-total", str(total + deleted.rowcount))
    db.execute("INSERT INTO meta VALUES (?,?)", (slot, json_bytes({
        "message": body.decode(), "signature": sig.hex()}).decode()))
    return body


def compact(db, prefix, p, pin, args, keys):
    require(args.stream in ("challenge","registration") and args.after is not None and args.through is not None
            and args.after < args.through and len(args.through.encode()) <= 1024
            and len(args.after.encode()) <= 1024, "invalid closed range")
    slot = prefix + "/tombstone/" + sha(json_bytes([args.stream, args.after, args.through]))
    stored = get_meta(db, slot)
    existing = json.loads(stored) if stored is not None else None
    if args.mode == "read-tombstone":
        require(existing is not None, "no tombstone")
    rows = []
    floor = db.execute("SELECT floor_s,floor_ns FROM time_floor WHERE id=1").fetchone()
    require(floor is not None, "no persisted trusted floor")
    for ident, row in candidates(db,p,args.stream,args.after,args.through):
        *parts, ns = ordered_time(row["expires_at"])
        require(parts[0] >= 1, "unrepresentable expiry")
        expires = calendar.timegm(tuple(parts) + (0,0,0))
        require((floor[0],floor[1]) >= (expires+p["retention_days"]*86400,ns), "inside minimum retention")
        state = row.pop("ceremony_state")
        require(type(state) is bytes, "invalid verifier state")
        rows.append({"id": ident, "other_fields_sha256": field_digest(row),
                     "bytes": len(state), "state_sha256": sha(state)})
    require(rows, "empty range")
    if existing is not None:
        body = existing["message"].encode()
        original = json.loads(body)
        require(original["profile"] == pin and
                [(r["id"],r["other_fields_sha256"]) for r in rows] ==
                [(r["id"],r["other_fields_sha256"]) for r in original["rows"]] and
                all(r["bytes"]==0 for r in rows), "tombstone residual differs")
        sig = bytes.fromhex(existing["signature"])
        verify(keys["tombstone"], body, sig)
        if args.mode == "compact":
            require(bounded_file(args.signature,64) == sig, "signature differs")
        return json_bytes(existing) if args.mode == "read-tombstone" else body
    require(all(r["bytes"] > 0 for r in rows), "range includes uncommitted or previously cleared state")
    held = db.execute("SELECT 1 FROM meta WHERE key GLOB ? AND value='active' LIMIT 1",
                      (prefix+"/case/*",)).fetchone()
    require(held is None, "scope held")
    body = json_bytes({"contract":"writ-local-ceremony-tombstone/1", "profile":pin,
                       "hold_revision":int(get_meta(db,prefix+"/revision") or "0"),
                       "stream":args.stream,"after":args.after,"through":args.through,"rows":rows})
    if args.mode == "prepare":
        return body
    sig = bounded_file(args.signature,64)
    verify(keys["tombstone"],body,sig)
    table, ident = ("challenges","challenge_id") if args.stream=="challenge" else ("registrations","registration_id")
    for row in rows:
        result = db.execute(f"UPDATE {table} SET ceremony_state=x'' WHERE {ident}=?", (row["id"],))
        require(result.rowcount == 1, "owner changed during compaction")
    db.execute("INSERT INTO meta VALUES (?,?)",
               (slot,json_bytes({"message":body.decode(),"signature":sig.hex()}).decode()))
    return body


def run(args):
    p, pin, keys = profile_for(args)
    prefix = "audit-retention-v1/" + sha(json_bytes([p["ledger_id"],p["tenant"],p["project"]]))
    applying = args.mode in ("hold","compact")
    if applying:
        require(args.signature is not None, "missing independent signature")
    with stopped_writer(args.ledger) as (path, check):
        for owner in (path,path.parent,Path(str(path)+".owner")):
            owned_path(owner)
        query, _ = source_view(path)
        with closing(sqlite3.connect(path.as_uri()+("?mode=rw" if applying else query),uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if applying:
                db.execute("PRAGMA secure_delete=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,MAX_BYTES)
            db.execute("BEGIN IMMEDIATE" if applying else "BEGIN")
            require(schema_objects(db) == expected_schema(get_meta(db,"schema_version")) and
                    get_meta(db,"ledger_id")==p["ledger_id"] and get_meta(db,prefix+"/admission")==pin,
                    "scope policy not admitted by ledger owner")
            check()
            if args.mode in ("hold","prepare-hold"):
                result = change_hold(db,prefix,pin,args,keys)
            elif args.stream == "read-session-begin-denial":
                result = expire_read_session_denials(db, p, prefix, pin, args, keys)
            else:
                result = compact(db,prefix,p,pin,args,keys)
            check()
            db.commit()
            return result


def main():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("mode", choices=("prepare","compact","read-tombstone","prepare-hold","hold"))
    command.add_argument("--profile",type=Path,required=True)
    command.add_argument("--profile-sha256",required=True)
    command.add_argument("--ledger",type=Path,required=True)
    command.add_argument("--stream",choices=("registration","challenge","read-session-begin-denial"))
    command.add_argument("--after")
    command.add_argument("--through")
    command.add_argument("--case")
    command.add_argument("--revision",type=int)
    command.add_argument("--action",choices=("place","release"))
    command.add_argument("--signature",type=Path)
    try:
        sys.stdout.buffer.write(run(command.parse_args()))
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, OverflowError, subprocess.CalledProcessError):
        command.exit(1,"local ceremony retention unavailable\n")


if __name__ == "__main__":
    main()
