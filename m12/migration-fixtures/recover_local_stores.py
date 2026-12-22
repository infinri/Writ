"""Capture and stage a stopped ledger, controlled-effect owner and snapshot owner."""

import argparse
from contextlib import ExitStack, closing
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
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from local_audit_segment import owned_path, source_view, stopped_writer
from migration_plan import unique_fields
import management_recovery
from sqlite_preflight import SCHEMA_DIR, expected_schema, schema_objects

NAMES = ("ledger", "effects", "snapshots")
OPENSSL = "/usr/bin/openssl"


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked_file(path, limit, private=True):
    info = owned_path(path, private)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit,
            "invalid operator file")


def read_profile(path, pin):
    checked_file(path, 16384)
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == pin, "profile differs from independent pin")
    profile = json.loads(raw, object_pairs_hook=unique_fields)
    fields = {"contract", "ledger_id", "generation", "max_bytes", "recipient_sha256"}
    require(isinstance(profile, dict), "unexpected recovery profile")
    if profile.get("contract") == "writ-controlled-local-recovery/3":
        fields.add("control")
        management_recovery.profile(profile["control"])
    if profile.get("contract") in ("writ-controlled-local-recovery/2", "writ-controlled-local-recovery/3"):
        fields.add("recall")
        recall_checkpoint(profile["recall"])
    else:
        require(profile.get("contract") == "writ-controlled-local-recovery/1", "unexpected recovery contract")
    require(set(profile) == fields, "unexpected recovery profile")
    require(re.fullmatch("[0-9a-f]{32}", profile["ledger_id"])
            and re.fullmatch("[0-9a-f]{64}", profile["recipient_sha256"])
            and type(profile["generation"]) is int and profile["generation"] >= 1
            and type(profile["max_bytes"]) is int and 0 < profile["max_bytes"] < 2**63 - 65536,
            "invalid recovery profile")
    return profile


def recall_checkpoint(record):
    # Use the same scope, state and mutation-journal contract as the installed
    # Recall authority. The standalone three-store operator needs no Recall runtime.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "m8"))
    from durable_recall import RestoreCheckpoint
    from projection_fixture import ViewBinding
    from recall_fixture import Scope

    require(isinstance(record, dict) and set(record) == {"tenant", "project", "store_id", "revision",
            "state_sha256", "operations_sha256"}, "invalid Recall checkpoint")
    scope = Scope(record["tenant"], record["project"])
    return RestoreCheckpoint(ViewBinding(scope, record["store_id"], record["revision"]),
                             record["state_sha256"], record["operations_sha256"])


def verify_recall(path, record):
    checkpoint = recall_checkpoint(record)
    from durable_recall import SQLiteRecall
    from recall_fixture import GraphUnavailable

    try:
        SQLiteRecall(path, checkpoint.binding.scope, checkpoint.binding.store_id).verify_restore_candidate(checkpoint)
    except GraphUnavailable as exc:
        raise ValueError("Recall state or journal differs from checkpoint") from exc


def copy_databases(sources, directory, limit, recall=None, controls=None, catalog=None):
    with ExitStack() as holds:
        checks = []
        for source in sources:
            for path in (source.parent, source, Path(str(source) + ".owner")):
                owned_path(path)
            path, check = holds.enter_context(stopped_writer(source))
            checks.append(check)
        work = [(source, name, source_view(source)[0]) for source, name in zip(sources, NAMES, strict=True)]
        if recall is not None:
            checked_file(recall, limit)
            prior = recall.lstat()
            # Every Recall owner mutation takes a SQLite write transaction. Hold
            # its writer reservation alongside the broker owners through all copies.
            writer = holds.enter_context(closing(sqlite3.connect(recall.as_uri() + "?mode=rw", uri=True, timeout=0)))
            writer.execute("PRAGMA trusted_schema=OFF")
            writer.execute("BEGIN IMMEDIATE")
            work.append((recall, "recall", "?mode=ro"))
        if controls:
            for name, source in controls.items():
                if name == "publication_registry":
                    _, check = holds.enter_context(stopped_writer(source))
                    checks.append(check)
                checks.append(management_recovery.reserve(source, holds))
                work.append((source, name, "?mode=ro"))
            checks.append(management_recovery.lock_catalog(catalog, holds))
            target = directory / management_recovery.CATALOG
            with (catalog / management_recovery.CATALOG).open("rb") as src, target.open("xb") as out:
                copy_bounded(src, out, min(limit, 64 * 1024 * 1024))
            target.chmod(0o600)
            limit -= target.stat().st_size
        for source, name, uri in work:
            target = directory / name
            with closing(sqlite3.connect(source.as_uri() + uri, uri=True)) as db, closing(sqlite3.connect(target)) as dest:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("BEGIN")
                pages = db.execute("PRAGMA page_count").fetchone()[0]
                page_size = db.execute("PRAGMA page_size").fetchone()[0]
                require(pages * page_size <= limit, "snapshot exceeds configured budget")
                db.backup(dest)
            target.chmod(0o600)
            limit -= target.stat().st_size
            require(limit >= 0, "snapshot exceeds configured budget")
        for check in checks:
            check()
        if recall is not None:
            require(os.path.samestat(prior, recall.lstat()), "Recall source changed")


def canonical_digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def verify_snapshots(db):
    for tenant, project, identifier, manifest, count, total in db.execute(
            "SELECT tenant_id,project_id,snapshot_id,manifest_digest,file_count,total_size FROM snapshots"):
        files = []
        measured = 0
        for path, expected, size, body in db.execute("""
                SELECT f.path,f.blob_digest,f.size,b.bytes FROM snapshot_files f JOIN blobs b ON b.digest=f.blob_digest
                WHERE f.tenant_id=? AND f.project_id=? AND f.snapshot_id=? ORDER BY f.path""", (tenant, project, identifier)):
            require(len(body) == size and "sha256:" + hashlib.sha256(body).hexdigest() == expected,
                    "snapshot file extent or digest differs")
            measured += size
            files.append({"path": path, "digest": expected})
        require(len(files) == count and measured == total and
                canonical_digest({"contract": "writ-snapshot-manifest/1", "files": files}) == manifest,
                "snapshot manifest differs from restored content")
        identity = canonical_digest({"contract": "writ-snapshot-id/1", "tenant_id": tenant,
                                     "project_id": project, "manifest_digest": manifest})
        require(identifier == "snap-" + identity[7:], "snapshot scope or identifier differs")


def verify_cut(directory, ledger_id):
    with ExitStack() as stack:
        owners = []
        for name in NAMES:
            db = stack.enter_context(closing(sqlite3.connect((directory / name).as_uri() + "?immutable=1", uri=True)))
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            if name == "ledger":
                record = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                require(record is not None, "missing ledger schema")
                version = record[0]
                expected = expected_schema(version)
            else:
                with closing(sqlite3.connect(":memory:")) as expected_db:
                    expected_db.executescript((SCHEMA_DIR / (name + ".sql")).read_text())
                    expected = schema_objects(expected_db)
                version = {"effects": "writ-effects-2", "snapshots": "writ-snapshots-1"}[name]
            require(schema_objects(db) == expected
                    and db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() == (version,)
                    and db.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone() == (ledger_id,)
                    and db.execute("PRAGMA integrity_check(1)").fetchone() == ("ok",)
                    and db.execute("PRAGMA foreign_key_check").fetchone() is None, "unverified recovery store")
            owners.append(db)
        ledger, effects, snapshots = owners
        verify_snapshots(snapshots)
        refs = ledger.execute("""SELECT tenant_id,project_id,artifact_snapshot_id,artifact_digest FROM workflows
            UNION SELECT tenant_id,project_id,last_snapshot_id,last_artifact_digest FROM workflows
            WHERE last_snapshot_id IS NOT NULL OR last_receipt_id IS NOT NULL OR last_artifact_digest IS NOT NULL""")
        for ref in refs:
            require(snapshots.execute("""SELECT 1 FROM snapshots WHERE tenant_id=? AND project_id=?
                    AND snapshot_id=? AND manifest_digest=?""", ref).fetchone() == (1,), "missing scoped snapshot")
        for permit, tenant, key, fp, result, seq, et, ek, ef in effects.execute("""
                SELECT c.permit_id,c.tenant_id,c.idempotency_key,c.request_fingerprint,c.result,
                       e.seq,e.tenant_id,e.idempotency_key,e.request_fingerprint
                FROM consumed_permits c LEFT JOIN effects e USING (permit_id)"""):
            require(re.fullmatch(r"permit-[1-9][0-9]{0,18}", permit) and int(permit[7:]) < 2**63
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", fp)
                    and ((result == "applied" and seq is not None and (tenant,key,fp) == (et,ek,ef))
                         or (result == "failed" and seq is None)), "inconsistent consumed permit")
            receipt = ledger.execute("""SELECT r.status FROM receipts r JOIN receipt_permits p
                   USING(tenant_id,idempotency_key) WHERE p.permit_number=? AND r.tenant_id=?
                   AND r.idempotency_key=? AND r.fingerprint=?""", (int(permit[7:]),tenant,key,fp)).fetchone()
            terminal = "observed_success" if result == "applied" else "observed_failure"
            require(receipt and receipt[0] in ("dispatched", "unknown_reconcile", terminal),
                    "controlled effect has no matching dispatched intent")
        for number, tenant, key, fp, status in ledger.execute("""SELECT p.permit_number,r.tenant_id,
                r.idempotency_key,r.fingerprint,r.status FROM receipts r LEFT JOIN receipt_permits p
                USING(tenant_id,idempotency_key) WHERE r.status IN ('observed_success','observed_failure')"""):
            result = "applied" if status == "observed_success" else "failed"
            require(effects.execute("""SELECT 1 FROM consumed_permits WHERE permit_id=? AND tenant_id=?
                    AND idempotency_key=? AND request_fingerprint=? AND result=?""",
                    (f"permit-{number}",tenant,key,fp,result)).fetchone() == (1,), "terminal receipt lacks controlled outcome")


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def openssl(args):
    subprocess.run([OPENSSL, "cms", "-provider", "default", *map(str, args)], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "OPENSSL_CONF": "/dev/null"})


def run(args):
    profile = read_profile(args.profile, args.profile_sha256)
    record = profile.get("recall")
    names = (*NAMES, "recall") if record is not None else NAMES
    control = profile.get("control")
    if control is not None:
        names = (*names, *management_recovery.DATABASES, management_recovery.CATALOG)
    def verify_control(directory):
        if control is not None:
            management_recovery.verify(directory, control, (record["tenant"], record["project"]),
                                         args.control_verifier, profile["max_bytes"])
    checked_file(args.recipient, 65536, private=False)
    cert = args.recipient.read_bytes()
    require(hashlib.sha256(cert).hexdigest() == profile["recipient_sha256"], "wrong recovery recipient")
    parent = args.destination.parent.resolve(strict=True)
    require(stat.S_ISDIR(owned_path(parent, private=True).st_mode), "private destination parent required")
    limit = profile["max_bytes"]
    scratch = args.scratch.resolve(strict=True)
    require(stat.S_ISDIR(owned_path(scratch, private=True).st_mode),
            "private scratch space required")
    with TemporaryDirectory(dir=scratch) as private:
        work = Path(private)
        recipient, plain, sealed, members = work/"recipient", work/"archive", work/"envelope", work/"members"
        recipient.write_bytes(cert)
        members.mkdir(mode=0o700)
        if args.mode == "capture":
            sources = [getattr(args,name).absolute() for name in NAMES]
            require((args.recall is not None) == (record is not None), "Recall profile and source must agree")
            recall = args.recall.absolute() if record is not None else None
            controls = {name: getattr(args, name) for name in management_recovery.DATABASES if getattr(args, name) is not None}
            require((set(controls) == set(management_recovery.DATABASES) and args.catalog is not None)
                    if control is not None else (not controls and args.catalog is None), "control owners and profile must agree")
            copy_databases(sources, members, limit, recall, {name:path.absolute() for name,path in controls.items()},
                           args.catalog.absolute() if args.catalog else None)
            verify_control(members)
            if record is not None:
                verify_recall(members / "recall", record)
            verify_cut(members, profile["ledger_id"])
            with ZipFile(plain, "x", compression=ZIP_STORED) as archive:
                archive.writestr("profile.sha256", args.profile_sha256)
                for name in names:
                    archive.write(members/name, name)
            openssl(["-encrypt","-binary","-aes-256-gcm","-outform","DER","-in",plain,"-out",sealed,
                     "-recip",recipient,"-keyopt","rsa_padding_mode:oaep","-keyopt","rsa_oaep_md:sha256"])
            os.chmod(sealed,0o600)
            sync(sealed)
            # Never replace a generation. Verify an uncertain publication by recovery.
            with TemporaryDirectory(dir=parent) as publication:
                output = Path(publication) / "ciphertext"
                with sealed.open("rb") as src, output.open("xb") as dest:
                    copy_bounded(src, dest, limit + 65536)
                os.chmod(output, 0o600)
                sync(output)
                os.link(output, args.destination)
            sync(parent)
            return {"profile_sha256": args.profile_sha256, "archive_sha256": digest(sealed)}
        checked_file(args.archive, limit+65536)
        checked_file(args.key, 65536)
        # Open once and pin the exact ciphertext subsequently sent to the recovery provider.
        with args.archive.open("rb") as src, sealed.open("xb") as out:
            copy_bounded(src, out, limit + 65536)
        require(digest(sealed) == args.archive_sha256, "archive differs from independent pin")
        openssl(["-decrypt","-binary","-inform","DER","-in",sealed,"-recip",recipient,"-inkey",args.key,
                 "-out",plain])
        with ZipFile(plain) as archive:
            entries = archive.infolist()
            require([e.filename for e in entries] == ["profile.sha256", *names]
                    and all(e.compress_type == ZIP_STORED for e in entries)
                    and entries[0].file_size == 64 and sum(e.file_size for e in entries[1:]) <= limit
                    and archive.read(entries[0]) == args.profile_sha256.encode(), "invalid bound archive")
            for entry in entries[1:]:
                path = members/entry.filename
                with archive.open(entry) as src, path.open("xb") as out:
                    copy_bounded(src, out, entry.file_size)
                os.chmod(path,0o600)
                sync(path)
        verify_cut(members, profile["ledger_id"])
        if record is not None:
            verify_recall(members / "recall", record)
        verify_control(members)
        sync(members)
        with ExitStack() as stack:
            fd = os.open(parent,os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close,fd)
            fcntl.flock(fd,fcntl.LOCK_EX)
            if args.destination.exists():
                dest = args.destination
                require(stat.S_ISDIR(owned_path(dest,private=True).st_mode) and
                        set(x.name for x in dest.iterdir()) == set(names), "unexpected existing stage")
                for name in names:
                    checked_file(dest/name,limit)
                    require(digest(dest/name) == digest(members/name), "stage differs")
            else:
                with TemporaryDirectory(dir=parent) as publication:
                    candidate = Path(publication) / "stage"
                    candidate.mkdir(mode=0o700)
                    for name in names:
                        output = candidate / name
                        with (members / name).open("rb") as src, output.open("xb") as dest_file:
                            copy_bounded(src, dest_file, limit)
                        os.chmod(output, 0o600)
                        sync(output)
                    sync(candidate)
                    candidate.rename(args.destination)
            os.fsync(fd)
        result = {"profile_sha256": args.profile_sha256, "archive_sha256": args.archive_sha256,
                  "status": "verified offline stage"}
        if control is not None:
            result.update(contract="writ-verified-local-stage/1", tenant=record["tenant"],
                          project=record["project"], generation=profile["generation"],
                          identity_sha256=control["stores"]["identity"])
        return result


def copy_bounded(src, out, limit):
    while chunk := src.read(min(262144, limit + 1)):
        require(len(chunk) <= limit, "member exceeds size limit")
        out.write(chunk)
        limit -= len(chunk)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode",required=True)
    for mode in ("capture","restore"):
        command = sub.add_parser(mode)
        for name in ("profile","recipient","destination","scratch",*(NAMES if mode=="capture" else ("archive","key"))):
            command.add_argument("--"+name,type=Path,required=True)
        command.add_argument("--profile-sha256",required=True)
        command.add_argument("--control-verifier", type=Path,
                             default=Path(__file__).resolve().parents[2] / "bin/writ-manage-local")
        if mode == "capture":
            for name in ("recall", "catalog", *management_recovery.DATABASES):
                command.add_argument("--" + name.replace("_", "-"), type=Path)
        if mode=="restore":
            command.add_argument("--archive-sha256",required=True)
    args=parser.parse_args()
    try:
        print(json.dumps(run(args),sort_keys=True))
    except (ImportError,OSError,ValueError,TypeError,KeyError,sqlite3.Error,BadZipFile,subprocess.SubprocessError):
        parser.exit(1,"controlled local recovery unavailable\n")


if __name__ == "__main__":
    main()
