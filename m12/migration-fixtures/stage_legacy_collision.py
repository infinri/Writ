"""Stage a stopped SQLite ledger and bind its original legacy approval refusal for review."""

import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import io
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tarfile
from tempfile import TemporaryDirectory

from migration_plan import unique_fields

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "m10" / "storage-fixtures"))
from sqlite_copy_archive import add_member, publish_private_archive
from sqlite_preflight import inspect_source, json_bytes


@contextmanager
def stopped_writer(source):
    """Hold the production ledger's canonical .owner flock throughout publication."""
    path = source.resolve(strict=True)
    identity = path.stat()
    if not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1:
        raise ValueError("ambiguous ledger identity")
    owner = Path(str(path) + ".owner")
    lock = os.open(owner, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(lock)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("ambiguous owner lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def verify_identity():
            if (not os.path.samestat(metadata, owner.lstat()) or not os.path.samestat(identity, path.lstat())
                    or path.stat().st_nlink != 1 or source.resolve(strict=True) != path):
                raise ValueError("stopped source identity changed")

        verify_identity()
        yield path, verify_identity
    finally:
        os.close(lock)


def collision(db, tenant, project, request_id, challenge_id):
    # GRANT_REF_IN_USE aborts the ceremony savepoint before the decision
    # exists. Only the refused challenge is committed. The request can expire.
    rows = db.execute("""
        SELECT r.context, r.context_fingerprint, r.status, r.created_at, r.expires_at,
               c.policy_bundle_sha, marker.upgraded_from, creation.request_fingerprint
        FROM approval_requests r
        JOIN challenges c ON c.target_id=r.request_id AND c.tenant_id=r.tenant_id
             AND c.project_id=r.project_id AND c.context_fingerprint=r.context_fingerprint
        JOIN legacy_grants marker ON marker.label='approval/' || r.request_id
        JOIN grants g ON g.label=marker.label
        JOIN approval_events creation ON creation.target_id=r.request_id AND creation.kind='request_created'
             AND creation.tenant_id=r.tenant_id AND creation.project_id=r.project_id
             AND creation.at=r.created_at AND creation.policy_bundle_sha=c.policy_bundle_sha
             AND creation.provenance_version='writ-provenance-2'
             AND creation.actor_issuer IS NULL AND creation.actor_subject IS NULL
             AND creation.credential_id IS NULL AND creation.channel IS NULL
             AND creation.challenge_id IS NULL AND creation.ledger_seq IS NULL
        WHERE r.tenant_id=? AND r.project_id=? AND r.request_id=? AND c.challenge_id=?
          AND r.status IN ('pending','expired') AND c.status='refused' AND c.refusal_code='GRANT_REF_IN_USE'
          AND c.operation='approve' AND c.verdict='approved' AND c.revision=0
          AND NOT EXISTS (SELECT 1 FROM approval_grants
                          WHERE request_id=r.request_id OR label=marker.label OR challenge_id=c.challenge_id)
          AND NOT EXISTS (SELECT 1 FROM approval_decisions WHERE request_id=r.request_id
                          OR challenge_id=c.challenge_id OR grant_label=marker.label)
    """, (tenant, project, request_id, challenge_id)).fetchmany(2)
    if len(rows) != 1:
        raise ValueError("no unique scoped O-14 collision and terminal refusal")
    context, fingerprint, status, created, expires, policy, upgraded_from, request_fingerprint = rows[0]
    stored = json.loads(context, object_pairs_hook=unique_fields)
    bindings = {"context": "writ.approval-request-context.v1", "tenant_id": tenant, "project_id": project,
                "request_id": request_id, "policy_bundle_sha": policy, "request_fingerprint": request_fingerprint,
                "created_at": created, "expires_at": expires}
    if (not isinstance(stored, dict) or not isinstance(request_fingerprint, str)
            or not re.fullmatch("sha256:[a-f0-9]{64}", request_fingerprint) or not policy
            or not all(stored.get(k) == v for k, v in bindings.items())
            or fingerprint != "sha256:" + hashlib.sha256(context.encode("utf-8")).hexdigest()):
        raise ValueError("request context differs from stored bindings")
    return {"tenant": tenant, "project": project, "request_id": request_id, "challenge_id": challenge_id,
            "legacy_label": "approval/" + request_id, "upgraded_from": upgraded_from,
            "request_status": status, "context_fingerprint": fingerprint, "refusal_code": "GRANT_REF_IN_USE"}


def receipt_for(copy, expected_rows, scope):
    census = inspect_source(copy)
    if census["source_rows_sha256"] != expected_rows:
        raise ValueError("staged ledger differs from exact source history")
    with closing(sqlite3.connect(copy.resolve().as_uri() + "?immutable=1&mode=ro", uri=True)) as reader:
        reference = collision(reader, *scope)
        ledger_id, = reader.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone()
    with copy.open("rb") as native:
        payload_digest = hashlib.file_digest(native, "sha256").hexdigest()
    return {"contract": "writ-stopped-legacy-collision-stage/1", "collision": reference,
            "ledger_id": ledger_id, "source": census, "sqlite_sha256": payload_digest}


def write_package(output, copy, receipt):
    with copy.open("rb") as native, tarfile.open(fileobj=output, mode="w|", format=tarfile.USTAR_FORMAT) as tar:
        add_member(tar, "ledger.sqlite", native, os.fstat(native.fileno()).st_size)
        raw = json_bytes(receipt)
        add_member(tar, "receipt.json", io.BytesIO(raw), len(raw))


class ArchiveDigest:
    """Hash the exact package serialization without retaining another SQLite image."""

    def __init__(self):
        self.sha256 = hashlib.sha256()

    def write(self, data):
        self.sha256.update(data)
        return len(data)


def recover(destination, expected_rows, tenant, project, request_id, challenge_id):
    """Classify an uncertain publication using the stage and independently retained inputs."""
    directory = destination.parent.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid() or directory.st_mode & 0o077:
        raise ValueError("private recovery directory required")
    fd = os.open(destination, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as archive:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid() or before.st_mode & 0o077:
            raise ValueError("private recovery archive required")
        with TemporaryDirectory(dir=destination.parent) as private, tarfile.open(fileobj=archive, mode="r:") as tar:
            entries = iter(tar)
            first, second = next(entries, None), next(entries, None)
            if (first is None or second is None or next(entries, None) is not None
                    or first.type != tarfile.REGTYPE or first.pax_headers or first.sparse or first.name != "ledger.sqlite"
                    or first.size > before.st_size or second.type != tarfile.REGTYPE or second.pax_headers
                    or second.sparse or second.name != "receipt.json" or second.size > 65536):
                raise ValueError("unexpected recovery archive members")
            copy = Path(private) / "ledger.sqlite"
            with tar.extractfile(first) as payload, copy.open("xb") as native:
                shutil.copyfileobj(payload, native)
            expected = receipt_for(copy, expected_rows, (tenant, project, request_id, challenge_id))
            with tar.extractfile(second) as receipt:
                if receipt.read() != json_bytes(expected):
                    raise ValueError("staged receipt mismatch")
            expected_archive = ArchiveDigest()
            write_package(expected_archive, copy, expected)
        archive.seek(0)
        digest = hashlib.file_digest(archive, "sha256").hexdigest()
        if digest != expected_archive.sha256.hexdigest():
            raise ValueError("noncanonical stage archive")
        after = os.fstat(fd)
        if (not os.path.samestat(before, destination.lstat())
                or (after.st_size, after.st_ctime_ns) != (before.st_size, before.st_ctime_ns)):
            raise ValueError("recovery archive changed")
        os.fsync(fd)
        directory_fd = os.open(destination.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(directory, os.fstat(directory_fd)):
                raise ValueError("recovery directory changed")
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return digest


def stage(source, destination, expected_rows, tenant, project, request_id, challenge_id):
    """Publish one owner-private archive with a native, verified SQLite backup and receipt."""
    with stopped_writer(source) as (path, verify_identity):
        census = inspect_source(path)
        if census["source_rows_sha256"] != expected_rows:
            raise ValueError("source differs from independently retained row commitment")

        def write_archive(output):
            with TemporaryDirectory(dir=destination.parent, prefix=".writ-collision-") as private:
                copy = Path(private) / "ledger.sqlite"
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    db.execute("BEGIN")
                    reference = collision(db, tenant, project, request_id, challenge_id)
                    with closing(sqlite3.connect(copy)) as target:
                        db.backup(target)
                        target.execute("PRAGMA journal_mode=DELETE")
                receipt = receipt_for(copy, expected_rows, (tenant, project, request_id, challenge_id))
                if receipt["source"] != census or receipt["collision"] != reference:
                    raise ValueError("staged record differs from stopped source")
                verify_identity()
                write_package(output, copy, receipt)

        result = publish_private_archive(destination, write_archive)
        verify_identity()
        return result


@contextmanager
def candidate_owner(destination):
    """Serialize publication with the normal SQLite owner's .owner lock."""
    directory = os.open(destination.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent = os.fstat(directory)
        if parent.st_uid != os.geteuid() or parent.st_mode & 0o077 or destination.name.startswith(".writ-copy-"):
            raise ValueError("private candidate destination required")
        name = destination.name + ".owner"
        fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
        try:
            lock = os.fstat(fd)
            if not stat.S_ISREG(lock.st_mode) or lock.st_uid != os.geteuid() or lock.st_nlink != 1:
                raise ValueError("ambiguous candidate owner")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def verify():
                if (not os.path.samestat(lock, os.stat(name, dir_fd=directory, follow_symlinks=False))
                        or not os.path.samestat(parent, destination.parent.lstat())):
                    raise ValueError("candidate owner identity changed")
                for suffix in ("-wal", "-shm", "-journal"):
                    try:
                        os.stat(destination.name + suffix, dir_fd=directory, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    raise ValueError("candidate has SQLite journal state")
            verify()
            yield directory
            verify()
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def finish_candidate_link(destination, directory):
    """Recover a killed link publication without admitting an ambiguous ledger."""
    fd = os.open(destination.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        current = os.fstat(fd)
        if current.st_nlink == 2:
            # A crash after the create-only link and before staging_file's
            # unlink can leave the tool's private staging name on this inode.
            # The caller already rebuilt and matched every candidate byte.
            aliases = []
            for name in os.listdir(directory):
                if not re.fullmatch(r"\.writ-copy-[0-9a-f]{32}", name):
                    continue
                try:
                    metadata = os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if os.path.samestat(current, metadata):
                    aliases.append(name)
            if len(aliases) == 1:
                os.unlink(aliases[0], dir_fd=directory)
        if (os.fstat(fd).st_nlink != 1
                or not os.path.samestat(current, os.stat(destination.name, dir_fd=directory, follow_symlinks=False))):
            raise ValueError("ambiguous candidate identity")
        os.fsync(fd)
        os.fsync(directory)
    finally:
        os.close(fd)


def prepare_review(archive, destination, expected_rows, tenant, project, request_id, challenge_id, fresh):
    """Prepare a candidate ledger that ordinary serving readers reject."""
    if not re.fullmatch("sha256:[a-f0-9]{64}", fresh):
        raise ValueError("invalid successor fingerprint")
    scope = (tenant, project, request_id, challenge_id)
    verified_archive = recover(archive, expected_rows, *scope)

    def write_candidate(output):
        with TemporaryDirectory(dir=destination.parent) as private:
            private = Path(private)
            original = private / "original.sqlite"
            native = private / "candidate.sqlite"
            # Retain and authenticate one byte image before parsing the package.
            package = private / "verified.tar"
            with archive.open("rb") as source, package.open("xb") as frozen:
                shutil.copyfileobj(source, frozen)
            with package.open("rb") as frozen:
                if hashlib.file_digest(frozen, "sha256").hexdigest() != verified_archive:
                    raise ValueError("staged package changed")
                frozen.seek(0)
                with tarfile.open(fileobj=frozen, mode="r:") as tar:
                    with tar.extractfile("ledger.sqlite") as image, original.open("xb") as target:
                        shutil.copyfileobj(image, target)
            before = inspect_source(original)
            shutil.copyfile(original, native)
            schema = Path(__file__).resolve().parents[2] / "persistence" / "sqlite" / "src"
            # ATTACH inherits URI handling from this connection. Enable it
            # explicitly so the read-only original is opened with its flags
            # on builds where SQLite URI filenames default to disabled.
            with closing(sqlite3.connect(native.as_uri() + "?mode=rw", uri=True)) as db:
                reference = collision(db, *scope)
                old_context, = db.execute("SELECT context FROM approval_requests WHERE request_id=?", (request_id,)).fetchone()
                if fresh == json.loads(old_context)["request_fingerprint"]:
                    raise ValueError("successor requires a distinct sealed submission")
                db.execute("PRAGMA foreign_keys=ON")
                # Only the private candidate is modified. Production open refuses
                # its explicit review revision, even if passed the candidate path.
                if before["source_revision"] == "writ-ledger-6":
                    db.executescript((schema / "schema_delegation.sql").read_text())
                db.executescript((schema / "schema_collision_review.sql").read_text())
                db.execute("INSERT INTO legacy_collision_review VALUES (?,?,?,?)",
                           (request_id, challenge_id, expected_rows, fresh))
                db.commit()
                db.execute("ATTACH DATABASE ? AS original", (original.as_uri() + "?immutable=1&mode=ro",))
                for table in before["table_counts"]:
                    if not re.fullmatch("[a-z0-9_]+", table):
                        raise ValueError("unsupported source table")
                    predicate = " WHERE key <> 'schema_version'" if table == "meta" else ""
                    columns = len(db.execute(f'PRAGMA original.table_info("{table}")').fetchall())
                    group = ",".join(str(i) for i in range(1, columns + 1))
                    source = f'SELECT *, count(*) FROM original."{table}"{predicate} GROUP BY {group}'
                    target = f'SELECT *, count(*) FROM main."{table}"{predicate} GROUP BY {group}'
                    if (db.execute(source + " EXCEPT " + target + " LIMIT 1").fetchone()
                            or db.execute(target + " EXCEPT " + source + " LIMIT 1").fetchone()):
                        raise ValueError("carried history changed")
                if (collision(db, *scope) != reference or db.execute("PRAGMA foreign_key_check").fetchone()
                        or db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",)):
                    raise ValueError("candidate source history differs")
                db.execute("DETACH DATABASE original")
                if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                    raise ValueError("candidate WAL unavailable")
            with native.open("rb") as source:
                shutil.copyfileobj(source, output)

    with candidate_owner(destination) as directory:
        digest = publish_private_archive(destination, write_candidate)
        finish_candidate_link(destination, directory)
        return digest

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    stage_command = commands.add_parser("stage")
    stage_command.add_argument("source", type=Path)
    review = commands.add_parser("prepare-review")
    review.add_argument("archive", type=Path)
    review.add_argument("--successor-fingerprint", required=True)
    for command in (stage_command, commands.add_parser("recover"), review):
        command.add_argument("destination", type=Path)
        for name in ("expected-source-rows", "tenant", "project", "request-id", "challenge-id"):
            command.add_argument("--" + name, required=True)
    args = parser.parse_args()
    scope = (args.destination, args.expected_source_rows, args.tenant, args.project, args.request_id, args.challenge_id)
    try:
        if args.operation == "stage":
            print(stage(args.source, *scope))
        elif args.operation == "recover":
            print(recover(*scope))
        else:
            print(prepare_review(args.archive, *scope, args.successor_fingerprint))
    except (ValueError, OSError, sqlite3.Error, tarfile.TarError):
        parser.exit(1, "stopped legacy collision staging refused or unavailable\n")
