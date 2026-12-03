"""Durable staging of one independently verified offline restore preview."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory

from backup_fixture import MEMBERS
from restore_workflow import RestorePhase, stage_restore, verify_staged_backup


class StagingConflict(ValueError):
    """Observed staging cannot confirm the exact reviewed backup and destination."""


def read_staged_backup(path, progress):
    """Recover exact staged bytes under a verified preview, or return None when absent."""
    path = Path(path).absolute()
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise StagingConflict("restore staging must be a regular file")

    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True,
                                     isolation_level=None)) as sql:
            sql.execute("PRAGMA trusted_schema = OFF")
            sql.execute("BEGIN")
            binding = sql.execute("SELECT id, binding, manifest FROM preview LIMIT 2").fetchall()
            members = sql.execute("SELECT name, body FROM member LIMIT ?", (len(MEMBERS) + 1,)).fetchall()
            files = dict(members)
            if len(members) != len(MEMBERS) or len(files) != len(MEMBERS):
                raise StagingConflict("restore staging does not contain exactly one of each member")
            if len(binding) != 1 or binding[0][:2] != (1, progress.binding):
                raise StagingConflict("restore staging differs from the reviewed destination or backup")
            manifest = binding[0][2]
            verify_staged_backup(progress, manifest, files)
    except StagingConflict:
        raise
    except (sqlite3.Error, ValueError) as error:
        raise StagingConflict("restore staging could not confirm the reviewed backup bytes") from error
    return manifest, files


def stage_backup(path, progress, manifest, files):
    """Publish the exact backup exclusively and advance the preview after durable readback."""
    if progress.phase is not RestorePhase.PREVIEW:
        raise ValueError("restore staging requires the reviewed preview")
    files = dict(files)
    verify_staged_backup(progress, manifest, files)
    destination = Path(path).absolute()
    parent_fd = os.open(destination.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        observed = read_staged_backup(destination, progress)
        if observed is None:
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
            observed = read_staged_backup(destination, progress)
        if observed is None:
            raise StagingConflict("restore staging disappeared before readback")
        os.fsync(parent_fd)
        return stage_restore(progress, progress.binding, *observed)
    finally:
        os.close(parent_fd)


def recover_staged_restore(path, progress):
    """After a lost staging reply, recover the preview transition without the original streams."""
    if progress.phase is not RestorePhase.PREVIEW:
        raise ValueError("restore recovery requires the reviewed preview")
    destination = Path(path).absolute()
    observed = read_staged_backup(destination, progress)
    if observed is None:
        return None
    parent_fd = os.open(destination.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    return stage_restore(progress, progress.binding, *observed)
