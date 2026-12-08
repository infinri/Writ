"""Independently pinned Control Center stores used by the local cohort recovery operator."""

import argparse
from contextlib import closing, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "m10/storage-fixtures"))
from sqlite_preflight import digest_rows, json_bytes, schema_objects

DATABASES = ("management", "identity", "knowledge_policy", "publication_registry")
CATALOG = "catalog.checkpoint"
DIGEST = re.compile("[0-9a-f]{64}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def private_source(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
            and not info.st_mode & 0o022, "untrusted control store")
    return info


def checkpoint_db(db):
    schema = schema_objects(db)
    require(all(t in ("table", "trigger", "index", "view") for t, _, _, _ in schema)
            and all("VIRTUAL TABLE" not in ddl.upper() for _, _, _, ddl in schema),
            "unsupported control store schema")
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name COLLATE BINARY")]
    header = ["writ-local-control-sqlite/1", db.execute("PRAGMA application_id").fetchone()[0],
              db.execute("PRAGMA user_version").fetchone()[0], schema]
    return digest_rows(db, tables, hashlib.sha256(json_bytes(header)).hexdigest(), False, None)[0]


def profile(record):
    require(isinstance(record, dict) and record.keys() == {"stores", "policy_digest", "checkpoint_revision",
            "checkpoint_digest", "generation", "verifier_sha256"} and isinstance(record["stores"], dict)
            and record["stores"].keys() == set(DATABASES), "invalid control-store profile")
    require(isinstance(record["verifier_sha256"], str) and DIGEST.fullmatch(record["verifier_sha256"])
            and all(isinstance(pin, str) and DIGEST.fullmatch(pin) for pin in record["stores"].values())
            and all(isinstance(record[k], str) and re.fullmatch("sha256:[0-9a-f]{64}", record[k])
                    for k in ("policy_digest", "checkpoint_digest"))
            and type(record["checkpoint_revision"]) is int and 0 <= record["checkpoint_revision"] < 2**63
            and type(record["generation"]) is int and 0 < record["generation"] < 2**63, "invalid control-store pins")


def reserve(path, holds):
    before = private_source(path)
    conn = holds.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)))
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.execute("BEGIN IMMEDIATE")
    return lambda: require(os.path.samestat(before, path.lstat()), "control store replaced")


def lock_catalog(path, holds):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022,
            "untrusted evidence catalog")
    lock = path / "catalog.lock"
    prior = private_source(lock)
    handle = holds.enter_context(os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW), "rb"))
    require(os.path.samestat(prior, os.fstat(handle.fileno())), "catalog lock changed")
    fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    state = private_source(path / CATALOG)
    return lambda: require(os.path.samestat(info, path.lstat()) and os.path.samestat(prior, lock.lstat())
                           and os.path.samestat(state, (path / CATALOG).lstat()), "catalog changed")


def verify(directory, record, scope, binary, limit):
    with ExitStack() as handles:
        databases = {}
        for name in DATABASES:
            path = directory / name
            require(0 < path.stat().st_size <= limit, "oversize control store")
            db = handles.enter_context(closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)))
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, min(limit, 2**31 - 1))
            db.execute("BEGIN")
            require(db.execute("PRAGMA integrity_check(1)").fetchone() == ("ok",)
                    and db.execute("PRAGMA foreign_key_check").fetchone() is None
                    and checkpoint_db(db) == record["stores"][name], "control store commitment differs")
            databases[name] = db
        for name, table in (("ledger", "workflows"), ("ledger", "approval_requests"), ("snapshots", "snapshots")):
            db = handles.enter_context(closing(sqlite3.connect((directory / name).as_uri() + "?immutable=1", uri=True)))
            require(db.execute(f"SELECT 1 FROM {table} WHERE tenant_id<>? OR project_id<>? LIMIT 1", scope).fetchone()
                    is None, "control cohort contains a different operational scope")
        for name, app in (("management", 0x57524431), ("identity", 1464421681), ("knowledge_policy", 1464553521)):
            require(databases[name].execute("PRAGMA application_id").fetchone() == (app,), "control owner differs")
        policy = databases["knowledge_policy"].execute("""SELECT policy_digest,checkpoint_revision,checkpoint_digest,
            generation FROM knowledge_publications WHERE tenant=? AND project=?""", scope).fetchone()
        require(policy == tuple(record[k] for k in ("policy_digest", "checkpoint_revision", "checkpoint_digest",
                                                     "generation")), "selected knowledge policy differs")
        registry = databases["publication_registry"]
        head = registry.execute("""SELECT tenant,project,schema_version,audit_sequence FROM registry_head
                                WHERE singleton=1""").fetchone()
        require(head and head[:3] == (*scope, "writ-policy-registry/1") and head[3] ==
                registry.execute("SELECT coalesce(max(sequence),0) FROM publication_audit").fetchone()[0],
                "publication registry scope or head differs")
        if registry.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='management_intents'").fetchone():
            for human, intent, digest in registry.execute("""SELECT a.human,a.intent_digest,m.digest FROM
                    management_intents m JOIN publication_audit a USING(sequence)"""):
                context = databases["management"].execute("""SELECT context FROM publication_intents
                    WHERE tenant=? AND project=? AND subject=? AND intent_digest=? AND context_digest=?
                    AND refusal IS NULL""", (*scope, human, intent, digest)).fetchone()
                require(context and "sha256:" + hashlib.sha256(context[0].encode()).hexdigest() == digest,
                        "missing managed publication context")
        pin = {k: record[k] for k in ("checkpoint_revision", "checkpoint_digest", "generation")}
        pin.update(tenant=scope[0], project=scope[1])
        binary = Path(binary).absolute()
        binary_stat = binary.lstat()
        require(stat.S_ISREG(binary_stat.st_mode) and not binary_stat.st_mode & 0o022
                and binary_stat.st_uid in (0, os.geteuid()), "untrusted control verifier")
        with binary.open("rb") as executable:
            require(hashlib.file_digest(executable, "sha256").hexdigest() == record["verifier_sha256"],
                    "control verifier differs from independent package pin")
        checked = subprocess.run([binary, "verify-recovery-catalog", directory], input=json_bytes(pin),
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
                                 env={"PATH": "/usr/bin:/bin"})
        require(checked.returncode == 0 and checked.stdout == b"verified private catalog\n",
                "catalog scope, revision or generation differs")


if __name__ == "__main__":
    cmd = argparse.ArgumentParser(description="Compute the logical commitment of a retained control-store checkpoint")
    cmd.add_argument("database", type=Path)
    args = cmd.parse_args()
    try:
        path = args.database.absolute()
        private_source(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            print(checkpoint_db(db))
    except (OSError, ValueError, sqlite3.Error):
        cmd.exit(1, "control-store commitment unavailable\n")
