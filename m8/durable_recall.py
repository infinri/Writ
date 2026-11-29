"""Single-scope SQLite backing for the independent Recall transition contract."""

from contextlib import closing, contextmanager
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from management_fixture import CleanupReceipt, DeletionPlan, RecallManagement, RetentionPlan
from projection_fixture import ViewBinding
from recall_fixture import Consent, Edge, GraphUnavailable, Memory, Provenance, RetentionReport, timestamp

_SCHEMA = """
CREATE TABLE recall_state (
    row_id INTEGER PRIMARY KEY CHECK (row_id = 1),
    schema_version INTEGER NOT NULL CHECK (schema_version = 1),
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    store_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    state TEXT NOT NULL,
    state_sha256 TEXT NOT NULL
) STRICT
"""


def _state_digest(binding, raw):
    scope = binding.scope
    header = json.dumps([1, scope.tenant, scope.project, binding.store_id, binding.revision],
                        separators=(",", ":"))
    hasher = sha256(header.encode() + b"\0")
    hasher.update(raw.encode())
    return hasher.hexdigest()


def _check_scope(scope, row):
    if row["scope"] != asdict(scope):
        raise ValueError("stored Recall record differs from the pinned scope")


def _consent(scope, row):
    _check_scope(scope, row)
    return Consent(**{**row, "scope": scope, "evidence": Provenance(**row["evidence"])})


def _plan(scope, store_id, row):
    _check_scope(scope, row)
    if row["store_id"] != store_id:
        raise ValueError("stored cleanup receipt differs from the pinned generation")
    if "memory_id" in row:
        return DeletionPlan(scope, store_id, row["revision"], row["memory_id"])
    return RetentionPlan(scope, store_id, row["revision"], row["at"],
                         RetentionReport(**row["report"]))


def _encode(management, scope):
    graph = management._graph
    state = {
        "memories": [asdict(memory) for memory in graph._memories.values()],
        "expired": [[asdict(consent), expiry] for consent, expiry in graph._expired_revisions.values()],
        "edges": [asdict(edge) for edges in graph._outgoing.values() for edge in edges],
        "revoked": [[key[1], at] for key, at in graph._revocations.items()],
        "deleted": sorted(key[1] for key in graph._deleted),
        "deleted_consents": sorted(key[1] for key in graph._deleted_consents),
        "purged_through": graph._purged_through.get(scope, 0),
        "receipts": [asdict(receipt) for receipt in management._receipts.values()],
    }
    return json.dumps(state, sort_keys=True, separators=(",", ":"))


def _decode(binding, raw):
    scope = binding.scope
    management = RecallManagement(scope, binding.store_id)
    management._revision = binding.revision
    graph = management._graph
    state = json.loads(raw)
    for row in state["memories"]:
        consent = _consent(scope, row["consent"])
        memory = Memory(consent, row["text"], row["retained_until"])
        graph._memories[memory.key] = memory
    consents = [memory.consent for memory in graph._memories.values()]
    for row, until in state["expired"]:
        timestamp(until)
        consent = _consent(scope, row)
        graph._expired_revisions[scope, consent.memory_id, consent.revision] = consent, until
        consents.append(consent)
    for consent in sorted(consents, key=lambda value: value.revision):
        graph._consents[scope, consent.consent_id] = consent
        graph._heads[scope, consent.memory_id] = consent
    edges = []
    for row in state["edges"]:
        _check_scope(scope, row)
        edges.append(Edge(**{**row, "scope": scope, "evidence": Provenance(**row["evidence"])}))
    graph.reconcile(edges=edges)
    for consent_id, at in state["revoked"]:
        graph.revoke_consent(scope, consent_id, at)
    graph._deleted.update((scope, memory_id) for memory_id in state["deleted"])
    graph._deleted_consents.update((scope, consent_id) for consent_id in state["deleted_consents"])
    timestamp(state["purged_through"])
    graph._purged_through[scope] = state["purged_through"]
    for row in state["receipts"]:
        plan = _plan(scope, binding.store_id, row["plan"])
        management._receipts[plan] = CleanupReceipt(plan, row["committed_revision"])
    return management


class SQLiteRecall:
    """One caller-selected scope and store generation in an owned SQLite file."""

    def __init__(self, path, scope, store_id):
        self._binding = ViewBinding(scope, store_id, 0)
        self._uri = Path(path).absolute().as_uri()

    @classmethod
    def create(cls, path, scope, store_id):
        store = cls(path, scope, store_id)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        with store._connection(write=True) as sql:
            sql.execute(_SCHEMA)
            state = _encode(RecallManagement(scope, store_id), scope)
            sql.execute("INSERT INTO recall_state VALUES (1, 1, ?, ?, ?, 0, ?, ?)",
                        (scope.tenant, scope.project, store_id, state, _state_digest(store._binding, state)))
        return store

    @contextmanager
    def _connection(self, *, write):
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(f"{self._uri}?mode={mode}", uri=True, isolation_level=None)) as sql:
            if write:
                sql.execute("PRAGMA synchronous = FULL")
                sql.execute("PRAGMA secure_delete = ON")
            with sql:
                sql.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield sql

    def _load(self, sql):
        scope, store_id = self._binding.scope, self._binding.store_id
        row = sql.execute(
            "SELECT revision, state, state_sha256 FROM recall_state "
            "WHERE row_id = 1 AND schema_version = 1 AND tenant = ? AND project = ? AND store_id = ?",
            (scope.tenant, scope.project, store_id),
        ).fetchone()
        if row is None:
            raise GraphUnavailable("Recall store differs from the requested scope or generation")
        revision, raw, state_sha256 = row
        binding = ViewBinding(scope, store_id, revision)
        if _state_digest(binding, raw) != state_sha256:
            raise GraphUnavailable("stored Recall state digest differs")
        try:
            return _decode(binding, raw)
        except (KeyError, TypeError, ValueError) as error:
            raise GraphUnavailable("invalid stored Recall state") from error

    def _read(self, operation, *args):
        try:
            with self._connection(write=False) as sql:
                return operation(self._load(sql), *args)
        except sqlite3.Error as error:
            raise GraphUnavailable("Recall authority unavailable") from error

    def _write(self, expected_revision, operation, *args):
        with self._connection(write=True) as sql:
            state = self._load(sql)
            if expected_revision is not None:
                timestamp(expected_revision)
                if expected_revision != state.revision:
                    raise ValueError("Recall revision changed")
            previous_revision = state.revision
            result = operation(state, *args)
            if state.revision != previous_revision:
                scope, store_id = self._binding.scope, self._binding.store_id
                raw = _encode(state, scope)
                binding = ViewBinding(scope, store_id, state.revision)
                sql.execute("UPDATE recall_state SET revision = ?, state = ?, state_sha256 = ? "
                            "WHERE row_id = 1", (state.revision, raw, _state_digest(binding, raw)))
            return result

    def read_view(self, scope, at):
        if scope != self._binding.scope:
            raise ValueError("read view differs from the management scope")
        timestamp(at)
        return self._read(RecallManagement.read_view, scope, at)

    def reconcile(self, expected_revision, memories=(), edges=()):
        timestamp(expected_revision)
        self._write(expected_revision, RecallManagement.reconcile, memories, edges)

    def revoke(self, expected_revision, consent_id, at):
        timestamp(expected_revision)
        self._write(expected_revision, RecallManagement.revoke, consent_id, at)

    def preview_retention(self, at):
        return self._read(RecallManagement.preview_retention, at)

    def preview_deletion(self, memory_id):
        return self._read(RecallManagement.preview_deletion, memory_id)

    def apply_cleanup(self, plan):
        # Plan validation and exact receipt replay happen inside the write transaction.
        return self._write(None, RecallManagement.apply_cleanup, plan)
