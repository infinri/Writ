"""Durable staging of one independently verified offline restore preview."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import TemporaryDirectory

from backup_fixture import MEMBERS, sha256
from durable_backup import MAX_METADATA_BYTES
from restore_workflow import (
    RestorePhase, VerificationReport, review_restore, stage_restore, verify_staged_backup,
    verify_staged_sqlite,
)


class StagingConflict(ValueError):
    """Observed staging cannot confirm the exact reviewed backup and destination."""


@dataclass(frozen=True)
class AuditReview:
    """Binding and digest of an independently supplied audit continuity result."""

    binding: str
    evidence_sha256: str
    continuous: bool


def _private_regular(metadata):
    return (stat.S_ISREG(metadata.st_mode) and not metadata.st_mode & 0o077
            and metadata.st_uid == os.geteuid())


@contextmanager
def _staging_transaction(path, *, write=False):
    path = Path(path).absolute()
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        yield None
        return
    if not _private_regular(metadata):
        raise StagingConflict("restore staging must be a private regular file owned by the operator")

    access = "rw" if write else "ro"
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode={access}", uri=True,
                                     isolation_level=None)) as sql, sql:
            sql.execute("PRAGMA trusted_schema = OFF")
            if write:
                sql.execute("PRAGMA synchronous = FULL")
            sql.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield sql
    except sqlite3.Error as error:
        raise StagingConflict("restore staging transaction could not be confirmed") from error


def _read_staged_backup(sql, progress):
    binding = sql.execute(
        "SELECT id, binding = ?, CASE WHEN typeof(manifest) = 'blob' AND length(manifest) <= ? "
        "THEN manifest END FROM preview LIMIT 2", (progress.binding, MAX_METADATA_BYTES),
    ).fetchall()
    if len(binding) != 1 or binding[0][:2] != (1, 1):
        raise StagingConflict("restore staging differs from the reviewed destination or backup")
    manifest = binding[0][2]
    if manifest is None or sha256(manifest) != progress.backup.manifest_sha256:
        raise StagingConflict("restore staging could not confirm the reviewed backup bytes")
    # Only the independently pinned manifest can set the allocation budget.
    expected = {item["name"]: item["size"] for item in json.loads(manifest)["members"]}
    if set(expected) != set(MEMBERS) or sql.execute("SELECT count(*) FROM member").fetchone()[0] != len(MEMBERS):
        raise StagingConflict("restore staging does not contain exactly one of each member")
    files = {}
    for name, size in expected.items():
        row = sql.execute("SELECT body FROM member WHERE name = ? AND typeof(body) = 'blob' "
                          "AND length(body) = ?", (name, size)).fetchone()
        if row is None:
            raise StagingConflict("restore staging could not confirm the reviewed backup bytes")
        files[name] = row[0]
    try:
        verify_staged_backup(progress, manifest, files)
    except ValueError as error:
        raise StagingConflict("restore staging could not confirm the reviewed backup bytes") from error
    return manifest, files


def read_staged_backup(path, progress):
    """Recover exact staged bytes under a verified preview, or return None when absent."""
    with _staging_transaction(path) as sql:
        return None if sql is None else _read_staged_backup(sql, progress)


def _confirmed_stage(destination, parent_fd, progress):
    try:
        descriptor = os.open(destination.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                             dir_fd=parent_fd)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise StagingConflict("restore staging must be a private regular file") from error
    try:
        original = os.fstat(descriptor)
        if not _private_regular(original):
            raise StagingConflict("restore staging must be a private regular file owned by the operator")
        observed = read_staged_backup(destination, progress)
        if observed is None:
            raise StagingConflict("restore staging disappeared during readback")
        os.fsync(descriptor)
        os.fsync(parent_fd)
        try:
            named = os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False)
            directory = destination.parent.stat()
        except FileNotFoundError as error:
            raise StagingConflict("restore staging disappeared during readback") from error
        if (not os.path.samestat(original, named) or not _private_regular(named)
                or (original.st_mtime_ns, original.st_size) != (named.st_mtime_ns, named.st_size)
                or not os.path.samestat(os.fstat(parent_fd), directory)):
            raise StagingConflict("restore staging changed during readback")
        return stage_restore(progress, progress.binding, *observed)
    finally:
        os.close(descriptor)


def stage_backup(path, progress, manifest, files):
    """Publish the exact backup exclusively and advance the preview after durable readback."""
    if progress.phase is not RestorePhase.PREVIEW:
        raise ValueError("restore staging requires the reviewed preview")
    files = dict(files)
    verify_staged_backup(progress, manifest, files)
    destination = Path(path).absolute()
    parent_fd = os.open(destination.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        staged = _confirmed_stage(destination, parent_fd, progress)
        if staged is None:
            with TemporaryDirectory(dir=destination.parent) as directory:
                candidate = Path(directory) / "restore.sqlite"
                os.close(os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                with closing(sqlite3.connect(candidate, isolation_level=None)) as sql:
                    sql.execute("PRAGMA synchronous = FULL")
                    sql.execute("BEGIN IMMEDIATE")
                    with sql:
                        sql.execute("CREATE TABLE preview (id INTEGER PRIMARY KEY CHECK (id = 1), "
                                    "binding TEXT NOT NULL, manifest BLOB NOT NULL) STRICT")
                        sql.execute("CREATE TABLE member (name TEXT PRIMARY KEY, "
                                    "body BLOB NOT NULL) STRICT")
                        sql.execute("INSERT INTO preview VALUES (1, ?, ?)", (progress.binding, manifest))
                        sql.executemany("INSERT INTO member VALUES (?, ?)",
                                        ((name, files[name]) for name in MEMBERS))
                try:
                    os.link(candidate, destination.name, dst_dir_fd=parent_fd)
                except FileExistsError:
                    # A concurrent publish wins. Its exact committed bytes must match the preview.
                    pass
            staged = _confirmed_stage(destination, parent_fd, progress)
        if staged is None:
            raise StagingConflict("restore staging disappeared before readback")
        return staged
    finally:
        os.close(parent_fd)


def recover_staged_restore(path, progress):
    """After a lost staging reply, recover the preview transition without the original streams."""
    if progress.phase is not RestorePhase.PREVIEW:
        raise ValueError("restore recovery requires the reviewed preview")
    destination = Path(path).absolute()
    try:
        parent_fd = os.open(destination.parent, os.O_DIRECTORY | os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        return _confirmed_stage(destination, parent_fd, progress)
    finally:
        os.close(parent_fd)


def _review_inputs(progress, observed_destination, audit):
    if progress.phase is not RestorePhase.STAGED or observed_destination != progress.destination:
        raise ValueError("restore review differs from the staged destination")
    if (type(audit) is not AuditReview or audit.binding != progress.binding
            or audit.continuous is not True or type(audit.evidence_sha256) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", audit.evidence_sha256)):
        raise ValueError("expected exact independently reviewed audit continuity evidence")


def _review_receipt(sql, audit):
    table = sql.execute(
        "SELECT type FROM sqlite_schema WHERE name = 'restore_review'",
    ).fetchone()
    if table is None:
        return False
    if table != ("table",):
        raise StagingConflict("invalid staged restore review table")
    rows = sql.execute(
        "SELECT id, binding, audit_evidence_sha256 FROM restore_review LIMIT 2",
    ).fetchall()
    if not rows:
        return False
    if rows != [(1, audit.binding, audit.evidence_sha256)]:
        raise StagingConflict("restore review differs from independently retained audit evidence")
    return True


def review_staged_restore(path, progress, *, observed_destination, audit):
    """Record review readiness with exact staged bytes and independent audit evidence."""
    _review_inputs(progress, observed_destination, audit)
    with _staging_transaction(path, write=True) as sql:
        if sql is None:
            raise StagingConflict("restore review requires a staged backup")
        raw, files = _read_staged_backup(sql, progress)
        consistent = verify_staged_sqlite(
            progress, observed_destination=observed_destination, raw=raw, files=files,
        )
        ready = review_restore(progress, VerificationReport(audit.binding, consistent, audit.continuous))
        if not _review_receipt(sql, audit):
            sql.execute(
                "CREATE TABLE IF NOT EXISTS restore_review ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), binding TEXT NOT NULL, "
                "audit_evidence_sha256 TEXT NOT NULL) STRICT",
            )
            receipt = sql.execute(
                "INSERT INTO restore_review VALUES (1, ?, ?)",
                (audit.binding, audit.evidence_sha256),
            )
            if receipt.rowcount != 1 or not _review_receipt(sql, audit):
                raise StagingConflict("restore review receipt was not recorded")
        return ready


def recover_staged_review(path, progress, *, observed_destination, audit):
    """Reopen exact staged bytes and confirm the bound review receipt without writing."""
    _review_inputs(progress, observed_destination, audit)
    with _staging_transaction(path) as sql:
        if sql is None:
            return None
        raw, files = _read_staged_backup(sql, progress)
        if not _review_receipt(sql, audit):
            return None
        consistent = verify_staged_sqlite(
            progress, observed_destination=observed_destination, raw=raw, files=files,
        )
        return review_restore(progress, VerificationReport(audit.binding, consistent, audit.continuous))
