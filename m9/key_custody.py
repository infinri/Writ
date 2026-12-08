"""Installation key custodian for scoped J-3 metadata, named rotation and revocation."""
import argparse
from contextlib import ExitStack, closing
from datetime import datetime
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from installation_admin import (authorize, canonical, check, digest, exact, label, parse, peer_uid,
                               pin_evidence, read_exact, serve, version)

KEY = re.compile(r"(ingress|permit|acceptance-record|runner-attestation)/[a-z0-9._-]+\Z")
OPS = {"keys.list", "keys.rotate", "keys.revoke"}


def key(value):
    check(isinstance(value, str) and len(value) <= 64 and KEY.fullmatch(value))
    return value


def private_db(path, stack, mode):
    info = path.lstat()
    check(path.is_absolute() and stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "UNAVAILABLE")
    for parent in path.parents:
        entry = parent.lstat()
        check(stat.S_ISDIR(entry.st_mode) and entry.st_uid in (0, info.st_uid)
              and (not entry.st_mode & 0o022 or entry.st_uid == 0 and entry.st_mode & stat.S_ISVTX), "UNAVAILABLE")
    if mode == "rw":
        check(info.st_uid == os.geteuid() and not info.st_mode & 0o077, "UNAVAILABLE")
    db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                                                     timeout=1, isolation_level=None)))
    db.execute("PRAGMA trusted_schema=OFF")
    check(db.execute("PRAGMA journal_mode").fetchone()[0] in ("delete","persist","truncate"), "UNAVAILABLE")
    check(os.path.samestat(info, path.lstat()), "UNAVAILABLE")
    return db


def broker(path, owner, request):
    path = Path(path)
    check(path.is_absolute(), "UNAVAILABLE")
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        if parent == path:
            check(stat.S_ISSOCK(info.st_mode) and info.st_uid == owner and not info.st_mode & 0o077, "UNAVAILABLE")
        else:
            check(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, owner)
                  and (not info.st_mode & 0o022 or info.st_uid==0 and info.st_mode & stat.S_ISVTX), "UNAVAILABLE")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(2)
        channel.connect(str(path))
        check(peer_uid(channel) == owner, "UNAVAILABLE")
        data = canonical(request).encode()
        channel.sendall(struct.pack(">IB",len(data),1) + data)
        size, kind = struct.unpack(">IB",read_exact(channel,5))
        check(0 < size <= 65536 and kind == 1, "UNAVAILABLE")
        answer = parse(read_exact(channel,size))
        check(isinstance(answer,dict) and answer.get("ok") is True, "KEY_OWNER_REFUSED")
        return answer


def transact(path, installation, generation, req, token, catalog, attestor):
    tenant, project = version(req)
    op = req.get("operation")
    check(op in OPS and req.get("installation")==installation)
    with ExitStack() as stack:
        identity = private_db(path, stack, "ro")
        identity.execute("BEGIN")
        check(identity.execute("PRAGMA application_id").fetchone()==(1464421681,), "UNAVAILABLE")
        actor, expires = authorize(identity, tenant, project, installation, generation, token)
        check(identity.execute("SELECT 1 FROM local_projects WHERE tenant=? AND project=? AND archived=0",
                               (tenant, project)).fetchone(), "UNAUTHORIZED")
        state = private_db(catalog, stack, "rw")
        state.execute("BEGIN IMMEDIATE")
        check(state.execute("PRAGMA application_id").fetchone()==(0x574b4331,) and
              state.execute("PRAGMA user_version").fetchone()==(1,), "UNAVAILABLE")
        binding = state.execute("""SELECT ledger_id,broker_socket,broker_uid,revision FROM key_installation
                                WHERE single=1 AND installation=? AND generation=?""", (installation,generation)).fetchone()
        check(binding, "UNAVAILABLE")
        ledger, endpoint, uid, epoch = binding
        def invoke(command, **fields):
            return broker(endpoint, uid, {"op":command, "ledger_id":ledger, **fields})
        def assignment(k):
            row = state.execute("SELECT overlap_seconds,created,last_used FROM key_assignment WHERE key_id=? AND tenant=? AND project=?",
                                (key(k),tenant,project)).fetchone()
            check(row, "NOT_FOUND")
            return row
        def inspect(k):
            _, created, used = assignment(k)
            for observed in (created, used):
                if observed is not None:
                    check(isinstance(observed, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", observed), "UNAVAILABLE")
                    datetime.strptime(observed,"%Y-%m-%dT%H:%M:%SZ")
            answer = invoke("keys.inspect",key_id=k)
            check(answer["key_id"]==k, "UNAVAILABLE")
            return {name:answer[name] for name in ("key_id","purpose","fingerprint","status","not_before","expires")} | {
                "created":created, "last_used":used}
        if op == "keys.list":
            exact(req, ["after"] if "after" in req else [])
            after=req.get("after","")
            check(after=="" or key(after))
            rows=state.execute("SELECT key_id FROM key_assignment WHERE tenant=? AND project=? AND key_id>? ORDER BY key_id LIMIT 21",
                               (tenant,project,after)).fetchall()
            result={"keys":[inspect(k) for k, in rows[:20]], "next_after":rows[19][0] if len(rows)>20 else None}
        else:
            preview=req.get("preview")
            check(type(preview) is bool)
            exact(req,{"key_id","idempotency_key","preview"} | ({"successor_key_id"} if op=="keys.rotate" else set()) |
                      (set() if preview else {"confirmation"}))
            old = key(req["key_id"])
            old_assignment = assignment(old)
            new = key(req["successor_key_id"]) if op=="keys.rotate" else None
            if new:
                new_assignment = assignment(new)
                check(old != new and old.split("/")[0] == new.split("/")[0])
            request_key=label(req["idempotency_key"])
            intent=canonical({k:v for k,v in req.items() if k not in ("confirmation","preview")})
            retained=state.execute("""SELECT intent,confirmation,plan,outcome FROM key_changes
                                    WHERE actor=? AND request_key=?""",(actor,request_key)).fetchone()
            if retained:
                check(not preview and retained[0]==intent and retained[1]==req["confirmation"],"IDEMPOTENCY_CONFLICT")
                plan, confirmation = parse(retained[2]),retained[1]
                check(plan["installation_generation"]==generation and plan["ledger_id"]==ledger and
                      plan["custodian_revision"]==epoch and plan["credential"]==digest(token),"AUTHORIZATION_REQUIRED")
                if retained[3]:
                    check(int(time.time())<expires,"UNAUTHORIZED")
                    return {"version":"/manage/v1","ok":True,"result":parse(retained[3])}
            else:
                before=inspect(old)
                check(before["status"]=="active" if new else before["fingerprint"] and before["status"]!="revoked",
                      "KEY_OWNER_REFUSED")
                successor = None
                if new:
                    checked = invoke("keys.preview",key_id=new)
                    successor={k:checked[k] for k in ("key_id","fingerprint","not_before","expires")}
                    check(successor["key_id"]==new and before["fingerprint"]!=successor["fingerprint"],"KEY_OWNER_REFUSED")
                plan={"contract":"writ-key-change/1","intent":parse(intent),"actor":actor,"credential":digest(token),
                      "installation_generation":generation,"custodian_revision":epoch,"ledger_id":ledger,
                      "before":before,"successor":successor,
                      "overlap_seconds": max(old_assignment[0],new_assignment[0]) if new else None}
                confirmation=digest(canonical(plan).encode())
            if preview:
                result={"preview_digest":confirmation, "proposed":plan, "required_evidence":["stepup","key-custodian"]}
            else:
                check(confirmation==req["confirmation"],"REVISION_CONFLICT")
                def release():
                    now=int(time.time())
                    row=state.execute("""SELECT evidence,expires FROM key_release WHERE confirmation=? AND revoked=0
                                       AND valid_from<=? AND expires>?""",(confirmation,now,now)).fetchone()
                    check(row,"AUTHORIZATION_REQUIRED")
                    return label(row[0]),row[1]
                custody, deadline=release()
                stepup, until=pin_evidence(stack,{"stepup":attestor},"stepup",confirmation)
                if not retained:
                    state.execute("INSERT INTO key_changes VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                                  (actor,request_key,tenant,project,intent,confirmation,canonical(plan),custody,canonical(stepup)))
                    state.commit()   # Preserve exact intent before a possibly uncertain native commit.
                    state.execute("BEGIN IMMEDIATE")
                    new_binding=state.execute("SELECT ledger_id,broker_socket,broker_uid,revision FROM key_installation WHERE single=1 AND installation=? AND generation=?",
                                              (installation,generation)).fetchone()
                    check(new_binding==binding and assignment(old)==old_assignment and (not new or assignment(new)==new_assignment),
                          "REVISION_CONFLICT")
                    custody,deadline=release()
                until=min(expires,deadline,until)
                check(int(time.time())<until,"AUTHORIZATION_REQUIRED")
                if new:
                    target=plan["successor"]
                    raw=invoke("keys.reload",previous=old,**target,overlap_seconds=plan["overlap_seconds"],valid_until=until)
                    check(raw["key_id"]==new and raw["fingerprint"]==target["fingerprint"], "UNAVAILABLE")
                    outcome={"key_id":new,"fingerprint":target["fingerprint"],"status":"successor-loaded"}
                else:
                    raw=invoke("keys.revoke",scope={"kind":"key_id","key_id":old,"purpose":old.split("/")[0]},
                               reason="writ-key-change/1 "+confirmation,valid_until=until)["revocation"]
                    check(raw["key_id"]==old and raw["material_digest"]==plan["before"]["fingerprint"], "UNAVAILABLE")
                    outcome={"key_id":old,"status":"revoked","revocation_id":raw["revocation_id"],"ledger_seq":raw["ledger_seq"]}
                result=outcome | {"preview_digest":confirmation, "custody_evidence":custody,
                                  "stepup_evidence":stepup["evidence"]}
                state.execute("UPDATE key_changes SET outcome=? WHERE actor=? AND request_key=? AND outcome IS NULL",
                              (canonical(result),actor,request_key))
        state.commit()
        check(int(time.time())<expires,"UNAUTHORIZED")
        return {"version":"/manage/v1","ok":True,"result":result}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("identity-db","catalog","socket"):
        parser.add_argument("--"+name,required=True,type=Path)
    for name in ("installation","generation"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--client-uid",type=int,action="append",required=True)
    parser.add_argument("--client-group",type=int)
    parser.add_argument("--stepup",nargs=3,required=True,metavar=("OWNER_DB","IDENTITY","GENERATION"))
    args=parser.parse_args()
    def handle(path,installation,generation,request,token):
        return transact(path,installation,generation,request,token,args.catalog,args.stepup)
    serve(args.identity_db,args.socket,label(args.installation),label(args.generation),args.client_uid,args.client_group,handle)
