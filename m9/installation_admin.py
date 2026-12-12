"""Scoped project and account administration, served only by the management credential owner."""
import argparse
from contextlib import ExitStack, closing
import hashlib
import hmac
import json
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
from integration_configuration import read_payload, transact as configure
from project_disposition import assess as assess_disposition

LABEL = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
LIMIT = 40960
ROLES = {"viewer": "scoped_grants", "policy-author": "scoped_grants",
         "publisher": "scoped_grants", "security-auditor": "scoped_grants", "waiver-operator": "scoped_grants",
         "operator": "knowledge_operators", "memory-steward": "memory_stewards",
         "knowledge-curator": "knowledge_curators", "integration-admin": "integration_admins"}
READ = {"admin.recovery.inspect", "admin.migration.inspect", "admin.project.deletion_impact", "admin.project.inspect", "admin.account.inspect", "admin.change.history"}
PROJECT = {"admin.project.delete", "admin.project.create", "admin.project.rename", "admin.project.archive"}
ACCOUNT = {"admin.account.create", "admin.account.add", "admin.account.disable", "admin.account.enable"}
ASSIGN = {"admin.role.grant", "admin.role.revoke"}


class Refusal(Exception):
    pass


def check(ok, code="INVALID_REQUEST"):
    if not ok:
        raise Refusal(code)


def label(value):
    check(isinstance(value, str) and LABEL.fullmatch(value))
    return value


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def pairs(items):
    obj = {}
    for key, value in items:
        check(key not in obj)
        obj[key] = value
    return obj


def parse(raw):
    return json.loads(raw, object_pairs_hook=pairs)


def version(request):
    check(type(request) is dict and request.get("version") == "/manage/v1")
    scope = request.get("scope")
    check(type(scope) is dict and set(scope) == {"tenant", "project"})
    return label(scope["tenant"]), label(scope["project"])


def exact(request, fields):
    check(set(request) == {"version", "operation", "scope", "installation"} | set(fields))


def role_names(db, tenant, project, subject):
    roles = []
    for role, table in ROLES.items():
        if table == "integration_admins" and not has_table(db, table):
            continue
        if table == "scoped_grants":
            present = db.execute("SELECT 1 FROM scoped_grants WHERE tenant=? AND project=? AND subject=? AND role=?",
                                 (tenant, project, subject, role)).fetchone()
        else:
            present = db.execute(f"SELECT 1 FROM {table} WHERE tenant=? AND project=? AND subject=?", (tenant, project, subject)).fetchone()
        if present:
            roles.append(role)
    return sorted(roles)


def account(db, tenant, project, subject):
    roles = role_names(db, tenant, project, subject)
    local = db.execute("SELECT active FROM local_project_accounts WHERE tenant=? AND project=? AND subject=?",
                       (tenant, project, subject)).fetchone()
    if local is None and not roles:
        return None
    principal = db.execute("SELECT active,realm FROM principals WHERE subject=?", (subject,)).fetchone()
    check(principal and principal[1] == "management", "UNAVAILABLE")
    return {"subject": subject, "active": bool(principal[0] and (local is None or local[0])), "roles": roles}


def has_table(db, table):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone() is not None


def project_state(db, tenant, project):
    row = db.execute("SELECT display_name,archived FROM local_projects WHERE tenant=? AND project=?", (tenant, project)).fetchone()
    if not row:
        return None
    state = {"display_name": row[0], "archived": bool(row[1])}
    if row[1] and has_table(db, "local_deleted_projects"):
        if db.execute("SELECT 1 FROM local_deleted_projects WHERE tenant=? AND project=?", (tenant, project)).fetchone():
            state["deleted"] = True
    return state


def authorize(db, tenant, project, installation, generation, credential):
    now = int(time.time())
    row = db.execute("""SELECT c.subject,c.expires FROM credentials c JOIN principals s USING(subject)
        JOIN installation_admins a ON a.subject=c.subject JOIN local_admin_installation i
        ON (i.tenant,i.installation)=(a.tenant,a.installation)
        WHERE i.single=1 AND i.generation=? AND i.installation=? AND a.tenant=? AND a.project=?
          AND NOT EXISTS (SELECT 1 FROM local_project_accounts l WHERE l.tenant=a.tenant AND l.project=a.project
                          AND l.subject=c.subject AND l.active=0)
          AND c.fingerprint=? AND s.active=1 AND s.realm='management' AND c.revoked=0 AND c.issued<=? AND ?<c.expires""",
        (generation, installation, tenant, project, digest(credential), now, now)).fetchone()
    check(row, "UNAUTHORIZED")
    return row


def set_role(db, tenant, project, subject, role, enabled):
    table = ROLES[role]
    if table == "scoped_grants":
        if enabled:
            db.execute("INSERT INTO scoped_grants(tenant,project,subject,role) VALUES(?,?,?,?)", (tenant, project, subject, role))
        else:
            db.execute("DELETE FROM scoped_grants WHERE tenant=? AND project=? AND subject=? AND role=?", (tenant, project, subject, role))
    elif enabled:
        db.execute(f"INSERT INTO {table}(tenant,project,subject) VALUES(?,?,?)", (tenant, project, subject))
    else:
        db.execute(f"DELETE FROM {table} WHERE tenant=? AND project=? AND subject=?", (tenant, project, subject))


def proposed(db, tenant, project, op, request, actor):
    if op in PROJECT:
        before = project_state(db, tenant, project)
        if op == "admin.project.delete":
            check(has_table(db, "local_deleted_projects"), "UNAVAILABLE")
            check(before and before["archived"] and not before.get("deleted"), "REVISION_CONFLICT")
            return before, {"display_name": project, "archived": True, "deleted": True}
        if op == "admin.project.create":
            check(before is None, "REVISION_CONFLICT")
        else:
            check(before and not before["archived"], "REVISION_CONFLICT")
        if op == "admin.project.archive":
            return before, dict(before, archived=True)
        name = request["display_name"]
        check(type(name) is str and 1 <= len(name) <= 128 and name.strip() == name and name.isprintable())
        return before, {"display_name": name, "archived": False}
    active = project_state(db, tenant, project)
    check(active and not active["archived"], "REVISION_CONFLICT")
    target = label(request["subject"])
    check(target != actor, "UNAUTHORIZED")
    before = account(db, tenant, project, target)
    if op == "admin.account.create":
        check(before is None and db.execute("SELECT 1 FROM principals WHERE subject=?", (target,)).fetchone() is None, "REVISION_CONFLICT")
        return before, {"subject": target, "active": True, "roles": []}
    if op == "admin.account.add":
        check(before is None, "REVISION_CONFLICT")
        check(db.execute("""SELECT 1 FROM local_tenant_accounts a JOIN principals s USING(subject)
            WHERE a.tenant=? AND a.subject=? AND s.realm='management' AND s.active=1""", (tenant, target)).fetchone(), "NOT_FOUND")
        return None, {"subject": target, "active": True, "roles": []}
    check(before is not None, "NOT_FOUND")
    if op in ASSIGN:
        role = request["role"]
        check(role in ROLES)
        check(before["active"], "REVISION_CONFLICT")
        roles = set(before["roles"])
        grant = op == "admin.role.grant"
        check((role in roles) != grant, "REVISION_CONFLICT")
        if grant:
            roles.add(role)
        else:
            roles.remove(role)
        return before, dict(before, roles=sorted(roles))
    enable = op == "admin.account.enable"
    check(before["active"] != enable, "REVISION_CONFLICT")
    # Installation, approval, identity-issuer and key-custodian grants remain with their respective owners.
    check(not db.execute("SELECT 1 FROM installation_admins WHERE tenant=? AND project=? AND subject=?", (tenant, project, target)).fetchone(),
          "UNAUTHORIZED")
    if enable:
        check(db.execute("SELECT active FROM principals WHERE subject=?", (target,)).fetchone() == (1,), "UNAUTHORIZED")
    return before, dict(before, active=enable, roles=[])


def apply(db, tenant, project, op, before, after):
    if op == "admin.project.delete":
        for table in set(ROLES.values()):
            db.execute(f"DELETE FROM {table} WHERE tenant=? AND project=?", (tenant, project))
        db.execute("DELETE FROM local_project_accounts WHERE tenant=? AND project=?", (tenant, project))
    if op in PROJECT:
        db.execute("""INSERT INTO local_projects VALUES(?,?,?,?) ON CONFLICT(tenant,project)
            DO UPDATE SET display_name=excluded.display_name, archived=excluded.archived""",
            (tenant, project, after["display_name"], int(after["archived"])))
        if op == "admin.project.delete":
            db.execute("INSERT INTO local_deleted_projects VALUES(?,?)", (tenant, project))
        return
    target = after["subject"]
    if op == "admin.account.create":
        db.execute("INSERT INTO principals VALUES(?,'management',1)", (target,))
        db.execute("INSERT INTO local_tenant_accounts VALUES(?,?)", (tenant, target))
    db.execute("""INSERT INTO local_project_accounts VALUES(?,?,?,?) ON CONFLICT(tenant,project,subject)
        DO UPDATE SET active=excluded.active""", (tenant, project, target, int(after["active"])))
    prior = set(before["roles"]) if before else set()
    following = set(after["roles"])
    for role in sorted(prior - following):
        set_role(db, tenant, project, target, role, False)
    for role in sorted(following - prior):
        set_role(db, tenant, project, target, role, True)


def required_evidence(operation):
    if operation in ("admin.project.archive", "admin.project.delete"):
        return ("stepup", "archive")
    if operation in ASSIGN or operation in ("admin.account.disable", "admin.account.enable"):
        return ("stepup",)
    return ()


def pin_evidence(stack, authorities, kind, statement):
    # Each owner serializes revocation with its own read transaction through the credential commit.
    config = authorities.get(kind)
    check(config, "AUTHORITY_UNAVAILABLE")
    path, identity, generation = config
    path = Path(path)
    check(path.is_absolute() and path.is_file() and not path.is_symlink(), "AUTHORITY_UNAVAILABLE")
    db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)))
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("BEGIN")
    check(db.execute("PRAGMA application_id").fetchone() == (0x57414431,) and
          db.execute("PRAGMA user_version").fetchone() == (1,) and
          db.execute("PRAGMA journal_mode").fetchone()[0] in ("delete", "truncate", "persist"),
          "AUTHORITY_UNAVAILABLE")
    row = db.execute("""SELECT e.evidence_id, e.valid_from, e.expires, a.head
        FROM administration_authority a JOIN administration_evidence e USING(head)
        WHERE a.single=1 AND a.purpose=? AND a.identity=? AND a.generation=?
          AND e.statement=? AND e.revoked=0""", (kind, identity, generation, statement)).fetchone()
    check(row, "AUTHORIZATION_REQUIRED")
    evidence, issued, limit, head = row
    if kind == "stepup":
        limit = min(limit, issued + 300)
    check(issued <= int(time.time()) < limit, "AUTHORIZATION_REQUIRED")
    return {"purpose": kind, "identity": identity, "generation": generation,
            "head": head, "evidence": label(evidence)}, limit


def execute(db, req, credential, installation, generation, stack, authorities):
    tenant, project = version(req)
    op = req.get("operation")
    check(req.get("installation") == installation, "NOT_FOUND")
    check(isinstance(op, str) and op in READ | PROJECT | ACCOUNT | ASSIGN)
    actor, expires = authorize(db, tenant, project, installation, generation, credential)
    revision = db.execute("SELECT coalesce(max(revision),0) FROM local_admin_changes WHERE tenant=? AND project=?", (tenant, project)).fetchone()[0]
    if op in READ:
        if op == "admin.recovery.inspect":
            exact(req, [])
            binding = authorities.get(("recovery", tenant, project))
            check(binding, "NOT_FOUND")
            path, expected = binding
            raw = read_payload(path, 4096)
            check(hashlib.sha256(raw).hexdigest() == expected, "UNAVAILABLE")
            result = parse(raw)
            pins = {"sha256", "stage_sha256", "profile_sha256", "archive_sha256"}
            counts = {"events", "through", "installation_identity_unrecorded", "generation"}
            check(isinstance(result, dict) and set(result) == {"contract", "tenant", "project"} | pins | counts
                  and result["contract"] == "writ-verified-local-recovery-drill/1"
                  and (result["tenant"], result["project"]) == (tenant, project)
                  and all(isinstance(result[k], str) and re.fullmatch(r"[a-f0-9]{64}", result[k]) for k in pins)
                  and all(type(result[k]) is int and 0 <= result[k] <= 2**53-1 for k in counts)
                  and result["generation"] > 0 and result["installation_identity_unrecorded"] <= result["events"],
                  "UNAVAILABLE")
        elif op == "admin.migration.inspect":
            exact(req, [])
            binding = authorities.get(("migration", tenant, project))
            check(binding, "NOT_FOUND")
            review, expected, selector = binding
            raw = read_payload(review, LIMIT)
            check(hashlib.sha256(raw).hexdigest() == expected, "UNAVAILABLE")
            result = parse(raw)
            # Both inputs come from the installer, never from a management request.
            check(result["contract"] == "writ-migration-preview/1" and result["scope"] == req["scope"]
                  and result["selection"] == parse(read_payload(selector, 2048))
                  and result["rollback_image"] == result["selection"]["package"], "UNAVAILABLE")
        elif op == "admin.project.deletion_impact":
            exact(req, [])
            state = project_state(db, tenant, project)
            check(state, "NOT_FOUND")
            result = {"project": state, "disposition": assess_disposition(stack, authorities, tenant, project)}
        elif op == "admin.account.inspect":
            exact(req, ["subject"])
            result = account(db, tenant, project, label(req["subject"]))
            check(result, "NOT_FOUND")
        elif op == "admin.project.inspect":
            exact(req, [])
            result = project_state(db, tenant, project)
        else:
            exact(req, ["after"])
            after = req["after"]
            check(type(after) is int and 0 <= after <= 2**53 - 1)
            rows = db.execute("""SELECT revision,subject,intent,happened,digest,evidence FROM local_admin_changes
                WHERE tenant=? AND project=? AND revision>? ORDER BY revision LIMIT 50""", (tenant, project, after))
            result = [
                {"revision": change, "actor": actor_name, "intent": parse(intent),
                 "happened": happened, "audit_record": record, "evidence": parse(evidence)}
                for change, actor_name, intent, happened, record, evidence in rows
            ]
        check(int(time.time()) < expires, "UNAUTHORIZED")
        return {"revision": revision, "records": result}
    fields = set()
    if op in ACCOUNT | ASSIGN:
        fields.add("subject")
    if op in ASSIGN:
        fields.add("role")
    if op in {"admin.project.create", "admin.project.rename"}:
        fields.add("display_name")
    preview = req.get("preview")
    check(type(preview) is bool)
    apply_fields = {"confirmation", "typed_confirmation"} if op == "admin.project.delete" else {"confirmation"}
    exact(req, fields | {"preview", "expected_revision", "idempotency_key"} | (set() if preview else apply_fields))
    if op == "admin.project.delete" and not preview:
        check(req["typed_confirmation"] == f"delete {tenant}/{project}")
    key = label(req["idempotency_key"])
    expected = req["expected_revision"]
    check(type(expected) is int and 0 <= expected < 2**53 - 1)
    intent = {k: v for k, v in req.items() if k not in ("preview", "confirmation", "typed_confirmation")}
    stored = db.execute("""SELECT intent,confirmation,digest,revision,after_state FROM local_admin_changes
                         WHERE subject=? AND request_key=?""", (actor, key)).fetchone()
    if stored:
        check(stored[0] == canonical(intent), "IDEMPOTENCY_CONFLICT")
        check(not preview and req["confirmation"] == stored[1], "IDEMPOTENCY_CONFLICT")
        return {"revision": stored[3], "state": parse(stored[4]), "audit_record": stored[2], "preview_digest": stored[1]}
    check(revision == expected, "REVISION_CONFLICT")
    before, after = proposed(db, tenant, project, op, req, actor)
    check(before != after, "REVISION_CONFLICT")
    plan = {"contract": "writ-local-admin/1", "installation": installation, "generation": generation,
          "actor": actor, "credential": digest(credential), "intent": intent, "before": before, "after": after}
    if op == "admin.project.delete":
        disposition = assess_disposition(stack, authorities, tenant, project)
        check(disposition["eligible"], "DISPOSITION_REQUIRED")
        plan["disposition"] = disposition
        expires = min(expires, disposition["valid_until"])
    confirmed = digest(canonical(plan).encode())
    if preview:
        return {
            "preview": True, "before": before, "proposed": after, "preview_digest": confirmed,
            "revision": revision, "required_evidence": required_evidence(op),
            "statement": plan,
        }
    check(isinstance(req["confirmation"], str) and hmac.compare_digest(req["confirmation"], confirmed), "REVISION_CONFLICT")
    evidence = [plan["disposition"]] if op == "admin.project.delete" else []
    for kind in required_evidence(op):
        item, deadline = pin_evidence(stack, authorities, kind, confirmed)
        evidence.append(item)
        expires = min(expires, deadline)
    seq, previous = db.execute("SELECT seq,digest FROM local_admin_changes ORDER BY seq DESC LIMIT 1").fetchone() or (0, "genesis")
    now = int(time.time())
    apply(db, tenant, project, op, before, after)
    event = digest(canonical([plan, evidence, seq + 1, previous, now]).encode())
    db.execute("INSERT INTO local_admin_changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (seq + 1, tenant, project, revision + 1, actor, key, canonical(intent), canonical(before), canonical(after),
                confirmed, previous, now, event, canonical(evidence), plan["credential"]))
    check(int(time.time()) < expires, "UNAUTHORIZED")
    return {"revision": revision + 1, "state": after, "audit_record": event, "preview_digest": confirmed}


def transact(path, installation, generation, request, credential, authorities):
    check(type(request) is dict)
    check(path.is_absolute() and path.is_file() and not path.is_symlink(), "UNAVAILABLE")
    check(type(credential) is bytes and 1 <= len(credential) <= 4096, "UNAUTHORIZED")
    write = request.get("preview") is False
    uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro")
    with ExitStack() as stack:
        db = stack.enter_context(closing(sqlite3.connect(uri, uri=True, timeout=1, isolation_level=None)))
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        check(db.execute("PRAGMA application_id").fetchone() == (1464421681,) and
              db.execute("PRAGMA user_version").fetchone() == (1,) and
              db.execute("PRAGMA journal_mode").fetchone()[0] in ("delete", "truncate", "persist"), "UNAVAILABLE")
        db.execute("BEGIN EXCLUSIVE" if write else "BEGIN")
        result = execute(db, request, credential, installation, generation, stack, authorities)
        db.commit()
        return {"version": "/manage/v1", "ok": True, "result": result}


def failure(code):
    return {"version": "/manage/v1", "ok": False, "error": {"code": code}}


def read_exact(channel, count):
    body = bytearray()
    while len(body) < count:
        piece = channel.recv(count - len(body))
        check(piece)
        body.extend(piece)
    return bytes(body)


def peer_uid(peer):
    if sys.platform.startswith("linux"):
        return struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
    if sys.platform == "darwin":
        import ctypes
        uid, gid = ctypes.c_uint(), ctypes.c_uint()
        get = ctypes.CDLL(None, use_errno=True).getpeereid
        get.argtypes = (ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint))
        get.restype = ctypes.c_int
        check(get(peer.fileno(), ctypes.byref(uid), ctypes.byref(gid)) == 0, "UNAUTHORIZED")
        return uid.value
    raise Refusal("UNAVAILABLE")


def serve(path, channel, installation, generation, client_uid, client_group, handler):
    check(channel.is_absolute() and not channel.exists() and not channel.is_symlink(), "UNAVAILABLE")
    parent = channel.parent.stat()
    check(parent.st_uid == os.geteuid() and stat.S_IMODE(parent.st_mode) & 0o022 == 0, "UNAVAILABLE")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        saved = os.umask(0o077)
        try:
            listener.bind(str(channel))
        finally:
            os.umask(saved)
        try:
            if client_group is not None:
                os.chown(channel, -1, client_group)
                os.chmod(channel, 0o660)
            listener.listen(8)
            while True:
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(3)
                    try:
                        check(peer_uid(peer) in client_uid, "UNAUTHORIZED")
                        catalog = path.lstat()
                        check(stat.S_ISREG(catalog.st_mode) and struct.unpack(">QQ", read_exact(peer, 16)) ==
                              (catalog.st_dev, catalog.st_ino), "UNAVAILABLE")
                        size = struct.unpack(">I", read_exact(peer, 4))[0]
                        check(1 <= size <= 4096)
                        token = read_exact(peer, size)
                        size = struct.unpack(">I", read_exact(peer, 4))[0]
                        check(1 <= size <= LIMIT)
                        reply = handler(path, installation, generation, parse(read_exact(peer, size)), token)
                    except Refusal as e:
                        reply = failure(str(e))
                    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, RecursionError, OverflowError):
                        reply = failure("UNAVAILABLE")
                    try:
                        payload = canonical(reply).encode()
                        peer.sendall(payload if len(payload) <= 65536 else canonical(failure("LIMIT_EXCEEDED")).encode())
                    except OSError:
                        pass
        finally:
            channel.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--identity-db", type=Path, required=True)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--installation", required=True)
    parser.add_argument("--generation", required=True)
    parser.add_argument("--client-uid", type=int, action="append", required=True)
    parser.add_argument("--client-group", type=int)
    for kind in ("stepup", "archive", "retention"):
        parser.add_argument("--" + kind, nargs=3, metavar=("OWNER_DB", "IDENTITY", "GENERATION"))
    parser.add_argument("--disposition", nargs=3, action="append", default=[], metavar=("OWNER_DB", "IDENTITY", "GENERATION"))
    parser.add_argument("--integration-catalog", type=Path,
                        help="serve only the separate installation configuration owner with read-only identity access")
    parser.add_argument("--migration-review", action="append", default=[], nargs=5,
                        metavar=("TENANT", "PROJECT", "PREVIEW", "SHA256", "IMAGE_SELECTION"))
    parser.add_argument("--recovery-review", action="append", default=[], nargs=4,
                        metavar=("TENANT", "PROJECT", "DRILL_RECEIPT", "SHA256"))
    options = parser.parse_args()
    authorities = {kind: getattr(options, kind) for kind in ("stepup", "archive", "retention") if getattr(options, kind)}
    for config in options.disposition:
        key = ("disposition", label(config[1]))
        check(key not in authorities)
        authorities[key] = config
    for tenant, project, report, expected in options.recovery_review:
        key = ("recovery", label(tenant), label(project))
        check(key not in authorities and re.fullmatch(r"[0-9a-f]{64}", expected) and Path(report).is_absolute())
        authorities[key] = (report, expected)
    for tenant, project, report, expected, selector in options.migration_review:
        key = ("migration", label(tenant), label(project))
        check(key not in authorities and re.fullmatch(r"[0-9a-f]{64}", expected)
              and Path(report).is_absolute() and Path(selector).is_absolute())
        authorities[key] = (report, expected, selector)
    if options.integration_catalog:
        check(not authorities)
        def handler(path, installation, generation, request, token):
            return configure(path, installation, generation, request, token, options.integration_catalog,
                             (check, version, exact, label, digest, canonical))
    else:
        def handler(path, installation, generation, request, token):
            return transact(path, installation, generation, request, token, authorities)

    serve(options.identity_db, options.socket,
          label(options.installation), label(options.generation),
          options.client_uid, options.client_group, handler)
