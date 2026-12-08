"""Select and install reviewed artifacts into installer-bound scoped destinations."""
from contextlib import ExitStack, closing
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time


def read_payload(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("file type")
        value = source.read(limit + 1)
    if len(value) > limit:
        raise ValueError("file length")
    return value


def payload_limit(kind):
    return {"pack-staging": 24 * 1024, "bound-command": 32 * 1024 * 1024,
            "advisory-hook": 1024 * 1024}[kind]


def fingerprint(value):
    return "sha256:" + hashlib.sha256(value).hexdigest()


def deliver(db, binding, revision, selected, source, target, initial, kind, check):
    # BEGIN IMMEDIATE orders every selector and delivery through this installer.
    # An interrupted rename can be recognized by its exact selected digest.
    target = Path(target)
    source = Path(source)
    check(source.is_absolute() and target.is_absolute() and source != target, "UNAVAILABLE")
    # The host's installed artifact lives in a directory owned by this installer.
    for directory in (target.parent, *target.parent.parents):
        meta = directory.lstat()
        check(stat.S_ISDIR(meta.st_mode) and meta.st_uid in (0, os.geteuid()) and
              (not meta.st_mode & 0o022 or (meta.st_uid == 0 and meta.st_mode & stat.S_ISVTX)),
              "UNAVAILABLE")
    check(target.parent.stat().st_uid == os.geteuid(), "UNAVAILABLE")
    last = db.execute("SELECT digest FROM integration_delivery WHERE binding=? ORDER BY revision DESC LIMIT 1",
                      (binding,)).fetchone()
    limit = payload_limit(kind)
    payload = read_payload(source, limit)
    check(fingerprint(payload) == selected, "ARTIFACT_CHANGED")
    try:
        meta = target.lstat()
        check(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.geteuid() and not meta.st_mode & 0o022,
              "DESTINATION_CHANGED")
        observed = fingerprint(read_payload(target, limit))
        if observed == selected:
            check(kind != "bound-command" or meta.st_mode & stat.S_IXUSR, "DESTINATION_CHANGED")
    except FileNotFoundError:
        observed = "absent"
    check(observed in {selected, last[0] if last else initial}, "DESTINATION_CHANGED")
    if observed != selected:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".writ-config-", delete=False) as staged:
            staged_path = Path(staged.name)
            try:
                staged.write(payload)
                staged.flush()
                os.fchmod(staged.fileno(), 0o755 if kind == "bound-command" else 0o600)
                os.fsync(staged.fileno())
                os.replace(staged_path, target)
            finally:
                staged_path.unlink(missing_ok=True)
    directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    if not db.execute("SELECT 1 FROM integration_delivery WHERE binding=? AND revision=?", (binding, revision)).fetchone():
        db.execute("INSERT INTO integration_delivery VALUES(?,?,?,?)", (binding, revision, selected, int(time.time())))


def transact(path, installation, generation, req, token, config_path, api):
    check, version, exact, label, digest, canonical = api
    tenant, project = version(req)
    check(req.get("installation") == installation, "NOT_FOUND")
    name = label(req.get("name"))
    op = req.get("operation")
    check(op in ("integration.inspect", "integration.select"))
    check(path.is_absolute() and config_path.is_absolute() and not path.is_symlink() and not config_path.is_symlink(), "UNAVAILABLE")
    with ExitStack() as stack:
        def connect(source, mode):
            db = stack.enter_context(closing(sqlite3.connect(source.as_uri() + "?mode=" + mode,
                                      uri=True, timeout=1, isolation_level=None)))
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            check(db.execute("PRAGMA journal_mode").fetchone()[0] in ("delete", "truncate", "persist"), "UNAVAILABLE")
            return db

        identity = connect(path, "ro")
        identity.execute("BEGIN")
        check(identity.execute("PRAGMA application_id").fetchone() == (1464421681,) and
              identity.execute("PRAGMA user_version").fetchone() == (1,), "UNAVAILABLE")
        now = int(time.time())
        principal = identity.execute("""SELECT c.subject,c.expires FROM credentials c JOIN principals p USING(subject)
            JOIN integration_admins a USING(subject) JOIN local_admin_installation i ON i.tenant=a.tenant
            JOIN local_projects j ON (j.tenant,j.project)=(a.tenant,a.project)
            WHERE c.fingerprint=? AND c.revoked=0 AND c.issued<=? AND ?<c.expires AND p.active=1 AND p.realm='management'
            AND i.installation=? AND i.generation=? AND a.tenant=? AND a.project=? AND j.archived=0
            AND NOT EXISTS(SELECT 1 FROM local_project_accounts l WHERE (l.tenant,l.project,l.subject)=
            (a.tenant,a.project,a.subject) AND l.active=0)""",
            (digest(token), now, now, installation, generation, tenant, project)).fetchone()
        check(principal, "UNAUTHORIZED")
        subject, expires = principal
        write = op == "integration.select" and req.get("preview") is False
        db = connect(config_path, "rw" if write else "ro")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        check(db.execute("PRAGMA application_id").fetchone() == (0x57494331,) and
              db.execute("PRAGMA user_version").fetchone() == (1,), "UNAVAILABLE")
        row = db.execute("""SELECT id,kind,destination,initial_digest FROM integration_binding
            WHERE installation=? AND generation=? AND tenant=? AND project=? AND name=?""",
            (installation, generation, tenant, project, name)).fetchone()
        check(row, "NOT_FOUND")
        binding, kind, destination, initial = row
        current = db.execute("""SELECT revision,digest FROM integration_selection WHERE binding=?
                              ORDER BY revision DESC LIMIT 1""", (binding,)).fetchone() or (0, None)
        if op == "integration.inspect":
            exact(req, {"name"})
            rows = db.execute("SELECT digest FROM integration_candidate WHERE binding=? AND available=1 ORDER BY digest LIMIT 65",
                              (binding,)).fetchall()
            check(len(rows) <= 64, "LIMIT_EXCEEDED")
            delivered = db.execute("SELECT revision,digest FROM integration_delivery WHERE binding=? ORDER BY revision DESC LIMIT 1",
                                   (binding,)).fetchone()
            try:
                observed = fingerprint(read_payload(destination, payload_limit(kind)))
                status = "matches recorded delivery" if delivered and observed == delivered[1] else "unconfirmed"
            except FileNotFoundError:
                status = "absent"
            except (OSError, ValueError):
                status = "unavailable"
            result = {"name": name, "kind": kind, "revision": current[0], "selected": current[1], "observed": status,
                      "last_delivered": delivered, "candidates": [r[0] for r in rows]}
        else:
            check(type(req.get("preview")) is bool)
            exact(req, {"name","digest","idempotency_key","expected_revision","preview"} | ({"confirmation"} if write else set()))
            key = label(req["idempotency_key"])
            expected = req["expected_revision"]
            check(type(expected) is int and 0 <= expected < 2**53-1)
            selected = req["digest"]
            check(type(selected) is str and len(selected) == 71)
            receipt = db.execute("""SELECT revision,digest,preview_digest FROM integration_selection
                                 WHERE binding=? AND subject=? AND request_key=?""", (binding, subject, key)).fetchone()
            plan = {"installation": installation, "generation": generation, "tenant": tenant, "project": project,
                    "name": name, "kind": kind, "expected_revision": expected, "digest": selected,
                    "subject": subject, "request_key": key}
            confirmation = digest(canonical(plan).encode())
            candidate = db.execute("SELECT source_path FROM integration_candidate WHERE binding=? AND digest=? AND available=1",
                                   (binding, selected)).fetchone()
            if not write:
                check(candidate and current[0] == expected and not receipt, "REVISION_CONFLICT")
                result = {"preview_digest": confirmation, "proposed": plan, "previous": current[1]}
            else:
                check(req.get("confirmation") == confirmation, "REVISION_CONFLICT")
                version_number = expected + 1
                if receipt:
                    check(receipt == (version_number, selected, confirmation), "IDEMPOTENCY_CONFLICT")
                else:
                    check(candidate and current[0] == expected, "REVISION_CONFLICT")
                    db.execute("INSERT INTO integration_selection VALUES(?,?,?,?,?,?,?)",
                               (binding, version_number, subject, key, selected, confirmation, now))
                check(int(time.time()) < expires, "UNAUTHORIZED")
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                installed = db.execute("SELECT 1 FROM integration_delivery WHERE binding=? AND revision=?",
                                       (binding, version_number)).fetchone()
                if not installed:
                    latest = db.execute("SELECT max(revision) FROM integration_selection WHERE binding=?", (binding,)).fetchone()
                    candidate = db.execute("SELECT source_path FROM integration_candidate WHERE binding=? AND digest=? AND available=1",
                                           (binding, selected)).fetchone()
                    check(candidate and latest == (version_number,), "SUPERSEDED")
                    deliver(db, binding, version_number, selected, candidate[0], destination, initial, kind, check)
                result = {"revision": version_number, "digest": selected, "kind": kind, "delivered": True}
        check(int(time.time()) < expires, "UNAUTHORIZED")
        db.commit()
        return {"version": "/manage/v1", "ok": True, "result": result}
