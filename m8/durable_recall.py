"""Single-scope SQLite backing for the independent Recall transition contract."""

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
import errno
from hashlib import sha256
from heapq import nsmallest
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from manage_removal import pending_removals
from reconcile_source import edge_fences, erased_edge, review_revisions
from management_fixture import (
    CleanupReceipt, DeletionPlan, RecallManagement, RetentionPlan, validate_cleanup_plan,
)
from projection_fixture import ViewBinding
from projection_snapshot import ProjectionLimitExceeded, ProjectionNode, ProjectionSnapshot
from recall_fixture import (
    CAPTURE_KINDS, Consent, Edge, GraphUnavailable, Memory, Provenance, RetentionReport, digest, identifier,
    timestamp, validate_walk, visible_interval,
)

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


_OPERATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS recall_operation (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    committed_revision INTEGER NOT NULL CHECK (committed_revision >= 0)
) STRICT
"""


@dataclass(frozen=True)
class OperationReceipt:
    operation_id: str
    binding: ViewBinding
    fingerprint: str


@dataclass(frozen=True)
class RestoreCheckpoint:
    binding: ViewBinding
    state_sha256: str
    operations_sha256: str

    def __post_init__(self):
        if type(self.binding) is not ViewBinding:
            raise ValueError("expected an exact Recall restore binding")
        digest(self.state_sha256)
        digest(self.operations_sha256)


def _state_digest(binding, raw):
    scope = binding.scope
    header = json.dumps([1, scope.tenant, scope.project, binding.store_id, binding.revision],
                        separators=(",", ":"))
    hasher = sha256(header.encode() + b"\0")
    hasher.update(raw.encode())
    return hasher.hexdigest()


def _publish_database(staging, destination):
    parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = destination.name + suffix
            try:
                os.stat(sidecar, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise FileExistsError(errno.EEXIST, "Recall destination has an existing SQLite sidecar",
                                  destination.with_name(sidecar))
        os.link(staging, destination.name, dst_dir_fd=parent_fd)
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)


def _backup_progress(status, _remaining, _total):
    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise GraphUnavailable("Recall backup source is busy")


def _check_scope(scope, row):
    if row["scope"] != asdict(scope):
        raise ValueError("stored Recall record differs from the pinned scope")


def _consent(scope, row):
    _check_scope(scope, row)
    return Consent(**{**row, "scope": scope, "evidence": Provenance(**row["evidence"])})


def _consent_record(consent):
    record = asdict(consent)
    # Retain the original bytes of imported consents and replay fingerprints.
    if consent.confidence_basis_points is None:
        del record["confidence_basis_points"]
    if consent.record_kind is None:
        del record["record_kind"]
    if consent.knowledge_class is None:
        del record["knowledge_class"]
    return record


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
        "memories": [{"consent": _consent_record(memory.consent), "text": memory.text,
                      "retained_until": memory.retained_until} for memory in graph._memories.values()],
        "expired": [[_consent_record(consent), expiry] for consent, expiry in graph._expired_revisions.values()],
        "edges": [asdict(edge) for edges in graph._outgoing.values() for edge in edges],
        "revoked": [[key[1], at] for key, at in graph._revocations.items()],
        "deleted": sorted(key[1] for key in graph._deleted),
        "deleted_consents": sorted(key[1] for key in graph._deleted_consents),
        "purged_through": graph._purged_through.get(scope, 0),
        "receipts": [asdict(receipt) for receipt in management._receipts.values()],
    }
    if management._correction_history:
        state["correction_records"] = state.pop("memories")
        state["correction_history"] = management._correction_history
    elif management._removal_history:
        state["lifecycle_records"] = state.pop("memories")
    elif management._visibility_history:
        state["managed_records"] = state.pop("memories")
    if management._capture_history:
        shape = next(k for k in ("correction_records", "lifecycle_records", "managed_records", "memories") if k in state)
        state["capture_records"] = state.pop(shape)
        state["capture_history"] = management._capture_history
    if management._source_reviews:
        shape = next(k for k in ("capture_records", "correction_records", "lifecycle_records", "managed_records", "memories") if k in state)
        state["review_records"] = state.pop(shape)
        state["source_reviews"] = management._source_reviews
    if management._removal_history:
        state["removal_history"] = management._removal_history
    if management._visibility_history:
        state["visibility_history"] = management._visibility_history
    return json.dumps(state, sort_keys=True, separators=(",", ":"))


def _visible_identifiers(binding, image, term, at, limit):
    """Project current consent-visible identifiers directly from the original v1 image."""
    heads = {}
    scope = binding.scope
    expected_scope = {"tenant": scope.tenant, "project": scope.project}

    def consider(consent, record):
        if consent["scope"] != expected_scope:
            raise ValueError("stored Recall record differs from the pinned scope")
        name, revision = consent["memory_id"], consent["revision"]
        if term in name.casefold():
            identifier(name)
            timestamp(revision)
            if revision < 1:
                raise ValueError("invalid consent revision")
            if name not in heads or revision > heads[name][0]:
                heads[name] = (revision, record)
            elif heads[name][0] == revision:
                raise ValueError("duplicate stored consent revision")

    for record in image["memories"]:
        consider(record["consent"], record)
    for consent, _ in image["expired"]:
        consider(consent, None)
    deleted = set(image["deleted"])
    deleted_consents = set(image["deleted_consents"])
    revoked = {}
    for consent_id, withdrawn_at in image["revoked"]:
        timestamp(withdrawn_at)
        if consent_id in revoked:
            raise ValueError("duplicate stored consent revocation")
        revoked[consent_id] = withdrawn_at
    found = []
    for name in sorted(heads):
        _, record = heads[name]
        if record is None or name in deleted:
            continue
        consent = _consent(scope, record["consent"])
        memory = Memory(consent, record["text"], record["retained_until"])
        starts, ends = visible_interval(memory)
        if consent.consent_id not in deleted_consents and starts <= at < min(ends, revoked.get(consent.consent_id, ends)):
            found.append(name)
            if len(found) == limit:
                break
    return found


def _decode(binding, raw):
    scope = binding.scope
    management = RecallManagement(scope, binding.store_id)
    management._revision = binding.revision
    graph = management._graph
    state = json.loads(raw)
    shape = ("review_records" if state.get("source_reviews") else
             "capture_records" if state.get("capture_history") else
             "correction_records" if state.get("correction_history") else
             "lifecycle_records" if state.get("removal_history") else
             "managed_records" if state.get("visibility_history") else "memories")
    shapes = {"review_records", "capture_records", "memories", "managed_records", "lifecycle_records", "correction_records"}
    if state.keys() & shapes != {shape}:
        raise ValueError("invalid Recall authority image version")
    records = state[shape]
    reviewed = set()
    if "source_reviews" in state:
        if not state["source_reviews"]:
            raise ValueError("empty Recall source review history")
        reviewed = review_revisions(state["source_reviews"], binding.revision)
        management._source_reviews = state["source_reviews"]
    if "removal_history" in state:
        if not state["removal_history"]:
            raise ValueError("empty Recall removal history")
        graph._pending_removal.update((scope, memory_id) for memory_id in
                                      pending_removals(state["removal_history"], binding.revision))
        management._removal_history = state["removal_history"]
    captures = {}
    if "capture_history" in state:
        previous = 0
        for event in state["capture_history"]:
            if not isinstance(event, dict) or set(event) != {"memory_id", "kind", "evidence", "actor", "at", "admission_id", "operation_id", "committed_revision"}:
                raise ValueError("invalid capture fields")
            for name in ("memory_id", "admission_id", "operation_id"):
                identifier(event[name])
            if (event["kind"] not in CAPTURE_KINDS
                    or not isinstance(event["evidence"], str)
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", event["evidence"])
                    or not isinstance(event["actor"], str)
                    or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", event["actor"])
                    or event["memory_id"] in captures):
                raise ValueError("invalid source capture")
            timestamp(event["at"])
            timestamp(event["committed_revision"])
            if not previous < event["committed_revision"] <= binding.revision:
                raise ValueError("invalid source capture order")
            previous = event["committed_revision"]
            captures[event["memory_id"]] = event
        if not captures:
            raise ValueError("empty capture history")
        management._capture_history = state["capture_history"]
    if "correction_history" in state:
        previous = 0
        for event in state["correction_history"]:
            if set(event) != {"memory_id", "predecessor_revision", "successor_revision", "parent_evidence",
                              "successor_evidence", "actor", "at", "admission_id", "operation_id", "committed_revision"}:
                raise ValueError("invalid correction fields")
            for name in ("memory_id", "admission_id", "operation_id"):
                identifier(event[name])
            for name in ("predecessor_revision", "successor_revision", "at", "committed_revision"):
                timestamp(event[name])
            for name in ("parent_evidence", "successor_evidence"):
                if type(event[name]) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", event[name]):
                    raise ValueError("invalid correction evidence")
            if (type(event["actor"]) is not str or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", event["actor"])
                    or not 0 < event["predecessor_revision"] == event["successor_revision"] - 1
                    or not previous < event["committed_revision"] <= binding.revision):
                raise ValueError("invalid correction lineage")
            previous = event["committed_revision"]
        if not previous:
            raise ValueError("empty correction history")
        management._correction_history = state["correction_history"]
    if "managed_records" in state or "visibility_history" in state:
        if "memories" in state or not state["visibility_history"]:
            raise ValueError("invalid managed Recall image")
        archived = set()
        operations = set()
        previous = 0
        for event in state["visibility_history"]:
            if set(event) != {"memory_id", "head_revision", "archived", "actor", "at",
                              "committed_revision", "operation_id"}:
                raise ValueError("invalid Recall visibility event")
            memory_id, operation = event["memory_id"], event["operation_id"]
            identifier(memory_id)
            identifier(operation)
            timestamp(event["head_revision"])
            timestamp(event["committed_revision"])
            timestamp(event["at"])
            if (type(event["actor"]) is not str or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", event["actor"])
                    or type(event["archived"]) is not bool or (memory_id in archived) == event["archived"]
                    or event["head_revision"] == 0 or operation in operations
                    or not previous < event["committed_revision"] <= binding.revision):
                raise ValueError("invalid Recall visibility history")
            previous = event["committed_revision"]
            operations.add(operation)
            if event["archived"]:
                archived.add(memory_id)
            else:
                archived.remove(memory_id)
        graph._archived.update((scope, memory_id) for memory_id in archived)
        management._visibility_history = state["visibility_history"]
    for row in records:
        consent = _consent(scope, row["consent"])
        memory = Memory(consent, row["text"], row["retained_until"])
        graph._memories[memory.key] = memory
    records_with_deadlines = [(memory.consent, memory.retained_until) for memory in graph._memories.values()]
    for row, until in state["expired"]:
        timestamp(until)
        consent = _consent(scope, row)
        graph._expired_revisions[scope, consent.memory_id, consent.revision] = consent, until
        records_with_deadlines.append((consent, until))
    last_note = {}
    for consent, deadline in sorted(records_with_deadlines, key=lambda pair: pair[0].revision):
        if consent.record_kind == "session_note":
            prior = last_note.get(consent.memory_id)
            if deadline > consent.expires_at or (prior is not None and
                    (consent.expires_at > prior[0] or deadline > prior[1])):
                raise ValueError("session note extends its admitted lifetime")
            last_note[consent.memory_id] = (consent.expires_at, deadline)
        capture = captures.get(consent.memory_id)
        if ((capture["kind"] if capture else None) != consent.record_kind or
                (capture and consent.revision == 1 and capture["evidence"] != consent.evidence.evidence_sha256)):
            raise ValueError("capture differs from consented lineage")
        graph._consents[scope, consent.consent_id] = consent
        graph._heads[scope, consent.memory_id] = consent
    edges = []
    for row in state["edges"]:
        _check_scope(scope, row)
        edges.append(Edge(**{**row, "scope": scope, "evidence": Provenance(**row["evidence"])}))
    fences = edge_fences(management._source_reviews)
    if any(erased_edge(fences, edge) for edge in edges):
        raise ValueError("Recall image contains a source-erased edge")
    graph.reconcile(edges=edges)
    for consent_id, at in state["revoked"]:
        graph.revoke_consent(scope, consent_id, at)
    graph._deleted.update((scope, memory_id) for memory_id in state["deleted"])
    graph._deleted_consents.update((scope, consent_id) for consent_id in state["deleted_consents"])
    if any((scope, name) not in graph._deleted and (scope, name, version) not in graph._memories
           and (scope, name, version) not in graph._expired_revisions for name, version in reviewed):
        raise ValueError("source review refers to an unknown memory revision")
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
        destination = Path(path).absolute()
        with TemporaryDirectory(dir=destination.parent) as directory:
            staging = Path(directory) / "recall.sqlite"
            store = cls(staging, scope, store_id)
            os.close(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            with store._connection(write=True) as sql:
                sql.execute(_SCHEMA)
                state = _encode(RecallManagement(scope, store_id), scope)
                sql.execute("INSERT INTO recall_state VALUES (1, 1, ?, ?, ?, 0, ?, ?)",
                            (scope.tenant, scope.project, store_id, state, _state_digest(store._binding, state)))
            _publish_database(staging, destination)
        return cls(destination, scope, store_id)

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
        state, _ = self._load_with_digest(sql)
        return state

    def _load_with_digest(self, sql, *, max_state_bytes=None):
        binding, raw, state_sha256 = self._verified_bytes(sql, max_state_bytes)
        try:
            return _decode(binding, raw), state_sha256
        except (KeyError, TypeError, ValueError) as error:
            raise GraphUnavailable("invalid stored Recall state") from error

    def _verified_bytes(self, sql, max_state_bytes):
        scope, store_id = self._binding.scope, self._binding.store_id
        if max_state_bytes is not None:
            # Check the byte length before decoding the state into Python, in the same snapshot.
            size = sql.execute(
                "SELECT length(CAST(state AS BLOB)) FROM recall_state "
                "WHERE row_id = 1 AND schema_version = 1 AND tenant = ? AND project = ? AND store_id = ?",
                (scope.tenant, scope.project, store_id),
            ).fetchone()
            if size is None or type(size[0]) is not int or size[0] > max_state_bytes:
                raise GraphUnavailable("Recall authority unavailable within the admitted size limit")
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
        return binding, raw, state_sha256

    def search_memory_ids(self, scope, at, query, limit, max_state_bytes):
        timestamp(at)
        if (scope != self._binding.scope or type(query) is not str or not query.strip()
                or len(query.encode()) > 128 or type(limit) is not int or not 1 <= limit <= 200
                or type(max_state_bytes) is not int or max_state_bytes <= 0):
            raise ValueError("invalid scoped memory search")
        try:
            with self._connection(write=False) as sql:
                binding, raw, _ = self._verified_bytes(sql, max_state_bytes)
                image = json.loads(raw)
                term = query.casefold()
                if set(image) == {"memories", "expired", "edges", "revoked", "deleted",
                                  "deleted_consents", "purged_through", "receipts"}:
                    names = _visible_identifiers(binding, image, term, at, limit)
                else:
                    # The full owner decoder validates versioned lifecycle and capture histories.
                    state = _decode(binding, raw)
                    names = nsmallest(limit, (name for owner, name in state._graph._heads
                                              if owner == scope and term in name.casefold()
                                              and state.get(name, at) is not None))
                return {"contract": "writ-recall-visible-identifiers/1", "advisory": True,
                        "binding": asdict(binding), "observed_at": at,
                        "memories": [{"id": name} for name in names]}
        except (KeyError, AttributeError, TypeError, ValueError, sqlite3.Error) as error:
            raise GraphUnavailable("invalid stored Recall search source") from error

    def _read(self, operation, *args, **kwargs):
        try:
            with self._connection(write=False) as sql:
                return operation(self._load(sql), *args, **kwargs)
        except sqlite3.Error as error:
            raise GraphUnavailable("Recall authority unavailable") from error

    def _write(self, expected_revision, operation, *args, operation_id=None, fingerprint=None, max_state_bytes=None):
        with self._connection(write=True) as sql:
            state, _ = self._load_with_digest(sql, max_state_bytes=max_state_bytes)
            if operation_id is not None:
                sql.execute(_OPERATION_SCHEMA)
                prior = sql.execute(
                    "SELECT fingerprint, committed_revision FROM recall_operation WHERE id = ?",
                    (operation_id,),
                ).fetchone()
                if prior is not None:
                    receipt = self._read_receipt_row(operation_id, prior, state.revision)
                    if receipt.fingerprint != fingerprint:
                        raise ValueError("Recall operation identity already has a different binding")
                    return receipt
            if expected_revision is not None:
                timestamp(expected_revision)
                if expected_revision != state.revision:
                    raise ValueError("Recall revision changed")
            previous_revision = state.revision
            result = operation(state, *args)
            if state.revision != previous_revision:
                scope, store_id = self._binding.scope, self._binding.store_id
                raw = _encode(state, scope)
                if max_state_bytes is not None and len(raw.encode()) > max_state_bytes:
                    raise GraphUnavailable("updated Recall authority exceeds the admitted size")
                binding = ViewBinding(scope, store_id, state.revision)
                changed = sql.execute(
                    "UPDATE recall_state SET revision = ?, state = ?, state_sha256 = ? "
                    "WHERE row_id = 1 AND revision = ?",
                    (state.revision, raw, _state_digest(binding, raw), previous_revision),
                )
                if changed.rowcount != 1:
                    raise GraphUnavailable("Recall write did not persist the expected revision")
            if operation_id is not None:
                committed_revision = (result.committed_revision if isinstance(result, CleanupReceipt)
                                      else state.revision)
                recorded = sql.execute("INSERT INTO recall_operation VALUES (?, ?, ?)",
                                       (operation_id, fingerprint, committed_revision))
                if recorded.rowcount != 1:
                    raise GraphUnavailable("Recall write did not persist the operation receipt")
                return self._operation_receipt(operation_id, committed_revision, fingerprint)
            return result

    def _operation_receipt(self, operation_id, revision, fingerprint):
        binding = ViewBinding(self._binding.scope, self._binding.store_id, revision)
        return OperationReceipt(operation_id, binding, fingerprint)

    def _read_receipt_row(self, operation_id, row, current_revision):
        fingerprint, revision = row
        try:
            digest(fingerprint)
            timestamp(revision)
        except ValueError as error:
            raise GraphUnavailable("invalid stored Recall operation receipt") from error
        if revision > current_revision:
            raise GraphUnavailable("Recall operation receipt is ahead of the current state")
        return self._operation_receipt(operation_id, revision, fingerprint)

    def read_operation_receipt(self, operation_id, *, max_state_bytes=None):
        """Read a committed mutation receipt without replaying the mutation."""
        identifier(operation_id)
        try:
            with self._connection(write=False) as sql:
                state, _ = self._load_with_digest(sql, max_state_bytes=max_state_bytes)
                table = sql.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'recall_operation'",
                ).fetchone()
                if table is None:
                    return None
                row = sql.execute(
                    "SELECT fingerprint, committed_revision FROM recall_operation WHERE id = ?",
                    (operation_id,),
                ).fetchone()
                if row is None:
                    return None
                return self._read_receipt_row(operation_id, row, state.revision)
        except sqlite3.Error as error:
            raise GraphUnavailable("Recall authority unavailable") from error

    def restore_checkpoint(self):
        """Pin state and all mutation receipts in one read-only SQLite view."""
        try:
            with self._connection(write=False) as sql:
                state, state_sha256 = self._load_with_digest(sql)
                return self._restore_checkpoint(sql, state, state_sha256)
        except sqlite3.Error as error:
            raise GraphUnavailable("Recall restore checkpoint unavailable") from error

    def _restore_checkpoint(self, sql, state, state_sha256):
        binding = ViewBinding(self._binding.scope, self._binding.store_id, state.revision)
        operations = sha256(b"writ-recall-restore-operations/1\0")
        table = sql.execute(
            "SELECT type FROM sqlite_schema WHERE name = 'recall_operation'",
        ).fetchone()
        if table is not None:
            if table != ("table",):
                raise GraphUnavailable("Recall operation records are unavailable")
            for operation_id, fingerprint, revision in sql.execute(
                "SELECT id, fingerprint, committed_revision FROM recall_operation ORDER BY id",
            ):
                try:
                    identifier(operation_id)
                except ValueError as error:
                    raise GraphUnavailable("invalid stored Recall operation identity") from error
                self._read_receipt_row(operation_id, (fingerprint, revision), binding.revision)
                row = json.dumps([operation_id, fingerprint, revision], separators=(",", ":"))
                operations.update(row.encode() + b"\n")
        return RestoreCheckpoint(binding, state_sha256, operations.hexdigest())

    def restore_projection_snapshot(self, checkpoint, at, *, max_nodes, max_edges):
        """Export topology only from the exact checkpointed candidate in one SQLite view."""
        if type(checkpoint) is not RestoreCheckpoint:
            raise ValueError("expected a current Recall restore checkpoint")
        for number in (at, max_nodes, max_edges):
            timestamp(number)
        try:
            with self._connection(write=False) as sql:
                state, state_sha256 = self._load_with_digest(sql)
                if self._restore_checkpoint(sql, state, state_sha256) != checkpoint:
                    raise GraphUnavailable("staged Recall snapshot differs from the current checkpoint")
                return self._project(state, checkpoint.binding, at, max_nodes, max_edges)
        except sqlite3.Error as error:
            raise GraphUnavailable("Recall restore projection unavailable") from error

    def projection_snapshot(self, binding, at, *, max_nodes, max_edges):
        """Read complete scoped topology for one exact authoritative binding."""
        if type(binding) is not ViewBinding:
            raise ValueError("expected an exact Recall projection binding")
        if (binding.scope, binding.store_id) != (self._binding.scope, self._binding.store_id):
            raise GraphUnavailable("Recall projection has a different scope or generation")
        for number in (at, max_nodes, max_edges):
            timestamp(number)
        return self._read(self._project, binding, at, max_nodes, max_edges)

    @staticmethod
    def _project(state, binding, at, max_nodes, max_edges):
        if state.revision != binding.revision:
            raise GraphUnavailable("Recall projection authority has advanced")
        graph = state._graph
        nodes = {}
        for scope, memory_id in sorted(graph._heads):
            head = graph._heads[scope, memory_id]
            memory = graph._memories.get((scope, memory_id, head.revision))
            if memory is None:
                continue
            starts, ends = graph._current_visibility(memory)
            if ends <= max(starts, at):
                continue
            if len(nodes) == max_nodes:
                raise ProjectionLimitExceeded("Recall topology exceeds the node budget")
            nodes[memory.key] = ProjectionNode(memory_id, head.revision, starts, ends)

        edges = []
        for origin, source in nodes.items():
            for edge in graph._outgoing.get(origin, ()):
                target = nodes.get((edge.scope, edge.target, edge.target_revision))
                if target is None:
                    continue
                starts = max(at, source.visible_from, target.visible_from, edge.evidence.observed_at)
                if starts >= min(source.visible_until, target.visible_until):
                    continue
                if len(edges) == max_edges:
                    raise ProjectionLimitExceeded("Recall topology exceeds the edge budget")
                edges.append(edge)
        return ProjectionSnapshot(binding, at, tuple(nodes.values()), tuple(edges))

    def verify_restore_candidate(self, checkpoint):
        """Verify this staged copy against an independently retained current checkpoint."""
        if type(checkpoint) is not RestoreCheckpoint:
            raise ValueError("expected a current Recall restore checkpoint")
        if self.restore_checkpoint() != checkpoint:
            raise GraphUnavailable("staged Recall snapshot differs from the current checkpoint")
        return checkpoint

    def stage_backup(self, path, checkpoint):
        """Publish a standalone SQLite copy matching a coordinator's pinned checkpoint."""
        if type(checkpoint) is not RestoreCheckpoint:
            raise ValueError("expected a current Recall restore checkpoint")
        if (checkpoint.binding.scope != self._binding.scope
                or checkpoint.binding.store_id != self._binding.store_id):
            raise GraphUnavailable("backup checkpoint differs from the requested scope or generation")
        destination = Path(path).absolute()
        with TemporaryDirectory(dir=destination.parent) as directory:
            staging = Path(directory) / "recall.sqlite"
            os.close(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            staged = SQLiteRecall(staging, self._binding.scope, self._binding.store_id)
            try:
                with (closing(sqlite3.connect(f"{self._uri}?mode=ro", uri=True, timeout=0)) as source,
                      closing(sqlite3.connect(staging)) as target):
                    target.execute("PRAGMA synchronous = FULL")
                    source.backup(target, progress=_backup_progress)
                    if target.execute("PRAGMA journal_mode = DELETE").fetchone() != ("delete",):
                        raise GraphUnavailable("Recall backup did not produce a standalone image")
            except sqlite3.Error as error:
                raise GraphUnavailable("Recall backup unavailable") from error
            staged.verify_restore_candidate(checkpoint)
            with staging.open("rb") as published:
                os.fsync(published.fileno())
            _publish_database(staging, destination)
        return checkpoint

    def _fingerprint(self, operation_id, kind, expected_revision, payload):
        identifier(operation_id)
        raw = json.dumps({
            "contract": "writ-recall-mutation/1",
            "scope": asdict(self._binding.scope),
            "store_id": self._binding.store_id,
            "operation_id": operation_id,
            "kind": kind,
            "expected_revision": expected_revision,
            "payload": payload,
        }, sort_keys=True, separators=(",", ":"))
        return sha256(raw.encode()).hexdigest()

    @contextmanager
    def _inspection(self, scope, at, max_state_bytes):
        timestamp(at)
        if scope != self._binding.scope or type(max_state_bytes) is not int or max_state_bytes <= 0:
            raise ValueError("invalid Recall inspection scope or byte limit")
        try:
            with self._connection(write=False) as sql:
                state, _ = self._load_with_digest(sql, max_state_bytes=max_state_bytes)
                yield state, {
                    "advisory": True,
                    "binding": asdict(ViewBinding(scope, self._binding.store_id, state.revision)),
                    "observed_at": at,
                }
        except sqlite3.Error as error:
            raise GraphUnavailable("Recall inspection unavailable") from error

    @staticmethod
    def _metadata(memory, corrections, captures, reviews):
        consent = memory.consent
        metadata = {
            "id": consent.memory_id, "revision": consent.revision,
            "provenance": asdict(consent.evidence),
            "confidence": (None if consent.confidence_basis_points is None else
                           {"basis_points": consent.confidence_basis_points,
                            "source": asdict(consent.evidence)}),
            "consent": {"id": consent.consent_id, "status": "active",
                        "granted_at": consent.granted_at, "expires_at": consent.expires_at},
            "retained_until": memory.retained_until,
        }

        if (consent.memory_id, consent.revision) in reviews:
            metadata["review_status"] = "needs_review"
        if consent.record_kind is not None:
            metadata["record_kind"] = consent.record_kind
            metadata["knowledge_class"] = consent.knowledge_class or "claim"
            capture = captures[consent.memory_id]
            metadata["capture"] = {name: capture[name] for name in
                                   ("actor", "at", "operation_id", "committed_revision", "evidence")}
        event = corrections.get((consent.memory_id, consent.revision))
        if event:
            metadata["supersedes"] = {"memory_id": consent.memory_id, "revision": event["predecessor_revision"],
                                      "evidence_sha256": event["parent_evidence"]}
        return metadata

    @staticmethod
    def _corrections(state):
        return {(row["memory_id"], row["successor_revision"]): row for row in state._correction_history}

    def inspect_memory(self, scope, memory_id, at, *, max_state_bytes):
        """Return visible advisory metadata for one memory at an authorized scope and time."""
        identifier(memory_id)
        with self._inspection(scope, at, max_state_bytes) as (state, report):
            memory = state.get(memory_id, at)
            captures = {r["memory_id"]: r for r in state._capture_history}
            reviews = review_revisions(state._source_reviews, state.revision)
            metadata = self._metadata(memory, self._corrections(state), captures, reviews) if memory else None
            if metadata and memory.consent.record_kind is not None:
                metadata["evidence_links"] = json.loads(memory.text)["evidence"]
            return {**report, "contract": "writ-recall-memory-inspection/1", "memory": metadata}

    def list_memories(self, scope, at, *, limit, max_state_bytes, after=None, expected_revision=None,query=None):
        """Page visible heads in identifier order, applying current visibility on each request."""
        if query is not None and (type(query) is not str or not query.strip() or len(query.encode())>128):
            raise ValueError("invalid memory query")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Recall page limit must be between 1 and 200")
        if after is not None:
            identifier(after)
            timestamp(expected_revision)
        elif expected_revision is not None:
            timestamp(expected_revision)
        with self._inspection(scope, at, max_state_bytes) as (state, report):
            if expected_revision is not None and state.revision != expected_revision:
                raise GraphUnavailable("Recall list revision changed")
            visible = (memory_id for (owner, memory_id) in state._graph._heads if owner == scope
                       and (after is None or memory_id > after) and (query is None or query.casefold() in memory_id.casefold()) and state.get(memory_id, at) is not None)
            ids = nsmallest(limit + 1, visible)
            corrections = self._corrections(state)
            captures = {r["memory_id"]: r for r in state._capture_history}
            reviews = review_revisions(state._source_reviews, state.revision)
            page = [self._metadata(state.get(memory_id, at), corrections, captures, reviews) for memory_id in ids[:limit]]
            return {**report, "contract": "writ-recall-memory-list/1", "memories": page,
                    "next_after": ids[limit - 1] if len(ids) > limit else None}

    def read_view(self, scope, at):
        if scope != self._binding.scope:
            raise ValueError("read view differs from the management scope")
        timestamp(at)
        return self._read(RecallManagement.read_view, scope, at)

    def read(self, scope, origin, at, *, max_depth, max_nodes, max_edges):
        if scope != self._binding.scope:
            raise ValueError("projection differs from the management scope")
        validate_walk(scope, origin, at, max_depth, max_nodes, max_edges)
        return self._read(RecallManagement.read, scope, origin, at, max_depth=max_depth,
                          max_nodes=max_nodes, max_edges=max_edges)

    def reconcile(self, expected_revision, memories=(), edges=(), *, operation_id=None):
        timestamp(expected_revision)
        memories = tuple(memories)
        if any(isinstance(memory, Memory) and memory.consent.record_kind is not None for memory in memories):
            raise ValueError("typed capture requires its admitted source and subject consent")
        fingerprint = None
        if operation_id is not None:
            memories, edges = tuple(memories), tuple(edges)
            if any(type(memory) is not Memory for memory in memories) or any(
                    type(edge) is not Edge for edge in edges):
                raise ValueError("expected Recall memory and edge records")
            fingerprint = self._fingerprint(operation_id, "reconcile", expected_revision, {
                "memories": [{"consent": _consent_record(row.consent), "retained_until": row.retained_until}
                             for row in memories],
                "edges": [asdict(row) for row in edges],
            })
        return self._write(expected_revision, RecallManagement.reconcile, memories, edges,
                           operation_id=operation_id, fingerprint=fingerprint)

    def revoke(self, expected_revision, consent_id, at, *, operation_id=None):
        timestamp(expected_revision)
        fingerprint = None if operation_id is None else self._fingerprint(
            operation_id, "revoke", expected_revision, {"consent_id": consent_id, "at": at},
        )
        return self._write(expected_revision, RecallManagement.revoke, consent_id, at,
                           operation_id=operation_id, fingerprint=fingerprint)

    def preview_retention(self, at):
        return self._read(RecallManagement.preview_retention, at)

    def preview_deletion(self, memory_id):
        return self._read(RecallManagement.preview_deletion, memory_id)

    def inspect_deletion(self, memory_id):
        return self._read(RecallManagement.inspect_deletion, memory_id)

    def apply_cleanup(self, plan, *, operation_id=None):
        fingerprint = None
        if operation_id is not None:
            validate_cleanup_plan(plan, self._binding.scope, self._binding.store_id)
            kind = "retain" if type(plan) is RetentionPlan else "delete"
            fingerprint = self._fingerprint(operation_id, kind, plan.revision, asdict(plan))
        return self._write(None, RecallManagement.apply_cleanup, plan,
                           operation_id=operation_id, fingerprint=fingerprint)
