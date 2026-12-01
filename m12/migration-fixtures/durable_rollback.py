"""Local SQLite replay of the receipt-backed migration rollback contract."""

from contextlib import closing, contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from reconciliation import (
    Lineage, ProjectedRow, RollbackReceipt, RollbackState, ScopedRecord,
    ScopedRelationship, apply_rollback, confirmed_rollback, index_lineage,
)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def decode_lineage(fields):
    key = fields["key"]
    key_type = ScopedRecord if "legacy_id" in key else ScopedRelationship
    return Lineage(**{**fields, "key": key_type(**key)})


class SQLiteRollback:
    """One reviewed synthetic migration scope in a caller-owned directory."""

    def __init__(self, path):
        self._uri = Path(path).absolute().as_uri()

    @classmethod
    def create(cls, path, state):
        if type(state) is not RollbackState or state.receipts:
            raise ValueError("expected a fresh scoped rollback state")
        index_lineage((row.lineage for row in state.rows), state.tenant, state.project)
        destination = Path(path).absolute()
        with TemporaryDirectory(dir=destination.parent) as directory:
            staging = Path(directory) / "rollback.sqlite"
            os.close(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            with cls(staging)._transaction(write=True) as sql:
                sql.execute("CREATE TABLE scope (id INTEGER PRIMARY KEY CHECK (id = 1), "
                            "tenant TEXT NOT NULL, project TEXT NOT NULL) STRICT")
                sql.execute("CREATE TABLE projected (id TEXT PRIMARY KEY, lineage TEXT NOT NULL, "
                            "created_by TEXT) STRICT")
                sql.execute("CREATE TABLE rollback_receipt (id TEXT PRIMARY KEY, plan TEXT NOT NULL, "
                            "removed TEXT NOT NULL) STRICT")
                sql.execute("INSERT INTO scope VALUES (1, ?, ?)", (state.tenant, state.project))
                sql.executemany("INSERT INTO projected VALUES (?, ?, ?)", (
                    (encode(asdict(row.lineage.key)), encode(asdict(row.lineage)), row.created_by_receipt)
                    for row in state.rows
                ))
            # Publish only the committed database, exclusively at the requested path.
            os.link(staging, destination)
        return cls(destination)

    @contextmanager
    def _transaction(self, *, write):
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(f"{self._uri}?mode={mode}", uri=True, isolation_level=None)) as sql:
            if write:
                sql.execute("PRAGMA synchronous = FULL")
            with sql:
                sql.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield sql

    def _load(self, sql):
        scope = sql.execute("SELECT tenant, project FROM scope WHERE id = 1").fetchone()
        if scope is None:
            raise ValueError("rollback store scope is unavailable")
        rows = []
        for key, raw, owner in sql.execute("SELECT id, lineage, created_by FROM projected ORDER BY id"):
            lineage = decode_lineage(json.loads(raw))
            if key != encode(asdict(lineage.key)):
                raise ValueError("rollback projection key differs from its lineage")
            rows.append(ProjectedRow(lineage, owner))
        index_lineage((row.lineage for row in rows), *scope)
        receipts = tuple(
            RollbackReceipt(key, plan, tuple(decode_lineage(row) for row in json.loads(raw)))
            for key, plan, raw in sql.execute("SELECT id, plan, removed FROM rollback_receipt ORDER BY id")
        )
        return RollbackState(*scope, tuple(rows), receipts)

    def read(self):
        with self._transaction(write=False) as sql:
            return self._load(sql)

    def confirm(self, plan, receipt, *, expected_receipt):
        """Discover a completed rollback after reconnecting, using a read-only transaction."""
        with self._transaction(write=False) as sql:
            return confirmed_rollback(self._load(sql), plan, receipt, expected_receipt=expected_receipt)

    def apply(self, plan, receipt, *, expected_receipt):
        with self._transaction(write=True) as sql:
            current = self._load(sql)
            updated, result = apply_rollback(current, plan, receipt, expected_receipt=expected_receipt)
            if updated is current:
                return result
            for entry in result.removed:
                deletion = sql.execute("DELETE FROM projected WHERE id = ? AND created_by = ?",
                                       (encode(asdict(entry.key)), expected_receipt))
                if deletion.rowcount != 1:
                    raise ValueError("rollback remove did not match the reviewed row")
            sql.execute("INSERT INTO rollback_receipt VALUES (?, ?, ?)",
                        (result.import_receipt, result.plan_sha256,
                         encode([asdict(entry) for entry in result.removed])))
            return result
