"""Local SQLite replay of the receipt-backed migration rollback contract."""

from contextlib import closing, contextmanager
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from reconciliation import (
    ImportReceipt, Lineage, ProjectedRow, Reconciliation, RollbackReceipt, RollbackState, ScopedRecord,
    ScopedRelationship, apply_rollback, confirmed_rollback, index_lineage, plan_digest,
    reconcile_export, validate_rollback_binding,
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
            # Publish only the committed database and persist its directory entry.
            parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.link(staging, destination.name, dst_dir_fd=parent_fd)
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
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

    @staticmethod
    def _stored_import_plan(sql, receipt_id):
        table = sql.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'import_receipt'",
        ).fetchone()
        if table is None:
            return None
        row = sql.execute("SELECT plan FROM import_receipt WHERE id = ?", (receipt_id,)).fetchone()
        return row[0] if row is not None else None

    @classmethod
    def _verify_stored_import(cls, sql, receipt):
        # Rollback can also consume externally retained import receipts.
        prior = cls._stored_import_plan(sql, receipt.receipt_id)
        if prior is not None and prior != receipt.plan_sha256:
            raise ValueError("rollback receipt differs from durable import binding")

    @classmethod
    def _confirmed_import(cls, sql, current, plan, receipt):
        if (current.tenant, current.project) != (plan.tenant, plan.project):
            raise ValueError("import store differs from reviewed scope")
        if any(prior.import_receipt == receipt.receipt_id for prior in current.receipts):
            raise ValueError("reviewed import receipt has already been rolled back")
        prior = cls._stored_import_plan(sql, receipt.receipt_id)
        owned = {row.lineage for row in current.rows if row.created_by_receipt == receipt.receipt_id}
        if prior is None:
            if owned:
                raise ValueError("import receipt identity is already present in the projection")
            return None
        if prior != receipt.plan_sha256:
            raise ValueError("import receipt has a different reviewed plan")
        if owned != set(receipt.created):
            raise ValueError("import projection differs from committed additions")
        return receipt

    def confirm_import(self, plan, *, receipt_id, expected_plan_sha256):
        """Discover a committed import against the exact reviewed plan without replaying it."""
        if type(plan) is not Reconciliation:
            raise ValueError("expected reviewed reconciliation")
        receipt = ImportReceipt(receipt_id, expected_plan_sha256, plan.additions)
        validate_rollback_binding(plan, receipt, receipt_id)
        with self._transaction(write=False) as sql:
            return self._confirmed_import(sql, self._load(sql), plan, receipt)

    def read_outcome(self, plan, *, receipt_id, expected_plan_sha256):
        """Read the exact final rollback or current import receipt from one transaction."""
        if type(plan) is not Reconciliation:
            raise ValueError("expected reviewed reconciliation")
        receipt = ImportReceipt(receipt_id, expected_plan_sha256, plan.additions)
        with self._transaction(write=False) as sql:
            current = self._load(sql)
            rollback = confirmed_rollback(current, plan, receipt, expected_receipt=receipt_id)
            if rollback is not None:
                self._verify_stored_import(sql, receipt)
                return rollback
            return self._confirmed_import(sql, current, plan, receipt)

    def confirm(self, plan, receipt, *, expected_receipt):
        """Discover a completed rollback after reconnecting, using a read-only transaction."""
        with self._transaction(write=False) as sql:
            result = confirmed_rollback(self._load(sql), plan, receipt, expected_receipt=expected_receipt)
            self._verify_stored_import(sql, receipt)
            return result

    def apply_import(self, raw, plan, *, receipt_id, expected_plan_sha256):
        """Commit reviewed synthetic additions and their import receipt together."""
        if (type(raw) is not bytes or type(plan) is not Reconciliation
                or sha256(raw).hexdigest() != plan.source_sha256
                or plan_digest(plan) != expected_plan_sha256):
            raise ValueError("import differs from the reviewed source or plan digest")
        receipt = ImportReceipt(receipt_id, expected_plan_sha256, plan.additions)
        validate_rollback_binding(plan, receipt, receipt_id)
        with self._transaction(write=True) as sql:
            current = self._load(sql)
            prior = self._confirmed_import(sql, current, plan, receipt)
            if prior is not None:
                return prior
            sql.execute("CREATE TABLE IF NOT EXISTS import_receipt (id TEXT PRIMARY KEY, "
                        "plan TEXT NOT NULL) STRICT")
            observed = reconcile_export(
                raw, existing=(row.lineage for row in current.rows), source_commit=plan.source_commit,
                source_digest=plan.source_sha256, tenant=plan.tenant, project=plan.project,
            )
            if observed != plan:
                raise ValueError("import projection has changed since review")
            sql.executemany("INSERT INTO projected VALUES (?, ?, ?)", (
                (encode(asdict(row.key)), encode(asdict(row)), receipt_id) for row in receipt.created
            ))
            sql.execute("INSERT INTO import_receipt VALUES (?, ?)", (receipt_id, expected_plan_sha256))
            persisted = self._load(sql)
            if self._stored_import_plan(sql, receipt_id) != receipt.plan_sha256:
                raise ValueError("import receipt did not persist")
            expected_rows = set(current.rows) | {ProjectedRow(row, receipt_id) for row in receipt.created}
            if set(persisted.rows) != expected_rows or persisted.receipts != current.receipts:
                raise ValueError("import projection differs from the reviewed write")
            return receipt

    def apply(self, plan, receipt, *, expected_receipt):
        with self._transaction(write=True) as sql:
            current = self._load(sql)
            updated, result = apply_rollback(current, plan, receipt, expected_receipt=expected_receipt)
            self._verify_stored_import(sql, receipt)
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
            persisted = self._load(sql)
            if confirmed_rollback(persisted, plan, receipt, expected_receipt=expected_receipt) is None:
                raise ValueError("rollback receipt did not persist")
            self._verify_stored_import(sql, receipt)
            if set(persisted.rows) != set(updated.rows) or set(persisted.receipts) != set(updated.receipts):
                raise ValueError("rollback changed unrelated migration state")
            return result
