"""Offline Recall graph fixture. All scope, consent and evidence inputs are synthetic."""

from collections import deque
from dataclasses import dataclass
import hashlib
import re
from typing import Protocol


def identifier(value):
    if type(value) is not str or not re.fullmatch(r"[a-z][a-z0-9._-]{0,95}", value):
        raise ValueError("invalid identifier")


def timestamp(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer timestamp")


def digest(value):
    if type(value) is not str or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("expected a pinned digest")


@dataclass(frozen=True, order=True)
class Scope:
    tenant: str
    project: str

    def __post_init__(self):
        if not all(type(value) is str and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value)
                   for value in (self.tenant, self.project)):
            raise ValueError("invalid tenant or project identifier")


@dataclass(frozen=True, order=True)
class Provenance:
    source_id: str
    evidence_sha256: str
    observed_at: int

    def __post_init__(self):
        if type(self.source_id) is str and self.source_id.startswith("import/sha256:"):
            digest(self.source_id[len("import/sha256:"):])
        else:
            identifier(self.source_id)
        timestamp(self.observed_at)
        if type(self.evidence_sha256) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", self.evidence_sha256):
            raise ValueError("expected a canonical catalog evidence digest")


CAPTURE_KINDS = frozenset(("decision", "experience", "preference", "tool_outcome",
                           "evidence_observation", "architecture_constraint", "session_note"))


@dataclass(frozen=True)
class Consent:
    scope: Scope
    consent_id: str
    subject_id: str
    memory_id: str
    revision: int
    evidence: Provenance
    content_sha256: str
    granted_at: int
    expires_at: int
    confidence_basis_points: int | None = None
    record_kind: str | None = None
    knowledge_class: str | None = None

    def __post_init__(self):
        for value in (self.consent_id, self.subject_id, self.memory_id):
            identifier(value)
        timestamp(self.revision)
        timestamp(self.granted_at)
        timestamp(self.expires_at)
        digest(self.content_sha256)
        if self.knowledge_class not in (None, "fact", "claim", "low_confidence_inference"):
            raise ValueError("unknown source-reported knowledge class")
        if self.knowledge_class is None and self.record_kind not in (None, "decision", "experience"):
            raise ValueError("typed knowledge must declare its source-reported class")
        if self.knowledge_class is not None and self.record_kind is None:
            raise ValueError("untyped memory cannot declare a knowledge class")
        if self.knowledge_class == "low_confidence_inference" and self.confidence_basis_points is None:
            raise ValueError("inference requires source-reported confidence")
        if self.record_kind is not None and self.record_kind not in CAPTURE_KINDS:
            raise ValueError("unknown Recall record kind")
        if self.confidence_basis_points is not None and (type(self.confidence_basis_points) is not int
                or not 0 <= self.confidence_basis_points <= 10_000):
            raise ValueError("expected a source-reported confidence in basis points")
        if (type(self.scope) is not Scope or type(self.evidence) is not Provenance
                or self.revision == 0 or self.granted_at >= self.expires_at):
            raise ValueError("invalid consent binding or lifetime")
        if self.record_kind is not None and self.evidence.evidence_sha256 != "sha256:" + self.content_sha256:
            raise ValueError("typed source differs from consented content")


@dataclass(frozen=True)
class Memory:
    consent: Consent
    text: str
    retained_until: int

    def __post_init__(self):
        timestamp(self.retained_until)
        if (type(self.consent) is not Consent or type(self.text) is not str or not self.text
                or self.retained_until <= max(self.consent.evidence.observed_at, self.consent.granted_at)):
            raise ValueError("invalid memory content or retention")
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.consent.content_sha256:
            raise ValueError("memory content differs from the consent binding")

    @property
    def key(self):
        return self.consent.scope, self.consent.memory_id, self.consent.revision


@dataclass(frozen=True, order=True)
class Edge:
    scope: Scope
    origin: str
    origin_revision: int
    target: str
    target_revision: int
    relation: str
    evidence: Provenance

    def __post_init__(self):
        identifier(self.origin)
        identifier(self.target)
        timestamp(self.origin_revision)
        timestamp(self.target_revision)
        if (type(self.scope) is not Scope or type(self.evidence) is not Provenance
                or self.origin == self.target or self.origin_revision == 0 or self.target_revision == 0
                or self.relation not in ("supports", "contradicts", "derived-from", "related-to")):
            raise ValueError("invalid scoped edge")


@dataclass(frozen=True)
class Walk:
    memories: tuple[Memory, ...]
    edges: tuple[Edge, ...]
    truncated: bool


class GraphUnavailable(RuntimeError):
    """The advisory graph backend could not answer a read."""


class GraphContractError(ValueError):
    """The backend returned a response outside the graph read contract."""


class GraphReadPort(Protocol):
    def get(self, scope: Scope, memory_id: str, at: int) -> Memory | None: ...

    def walk(self, scope: Scope, origin: str, at: int, *, max_depth: int,
             max_nodes: int, max_edges: int) -> Walk: ...


@dataclass(frozen=True)
class AdvisoryWalk:
    available: bool
    result: Walk


def advisory_walk(graph: GraphReadPort, scope: Scope, origin: str, at: int, *,
                  max_depth: int, max_nodes: int, max_edges: int) -> AdvisoryWalk:
    """Distinguish an unavailable graph from an empty, successful observation."""
    validate_walk(scope, origin, at, max_depth, max_nodes, max_edges)
    try:
        result = graph.walk(scope, origin, at, max_depth=max_depth,
                            max_nodes=max_nodes, max_edges=max_edges)
    except GraphUnavailable:
        return AdvisoryWalk(False, Walk((), (), False))
    validate_walk_result(result, scope, origin, at, max_depth, max_nodes, max_edges)
    return AdvisoryWalk(True, result)


def visible_interval(memory):
    consent = memory.consent
    return (max(consent.granted_at, consent.evidence.observed_at),
            min(consent.expires_at, memory.retained_until))


def validate_walk_result(result, scope, origin, at, max_depth, max_nodes, max_edges):
    if (type(result) is not Walk or type(result.memories) is not tuple
            or type(result.edges) is not tuple or type(result.truncated) is not bool
            or len(result.memories) > max_nodes or len(result.edges) > max_edges):
        raise GraphContractError("invalid graph response shape or budget")

    revisions = {}
    for memory in result.memories:
        if type(memory) is not Memory or memory.consent.scope != scope:
            raise GraphContractError("memory is outside the requested scope")
        starts, ends = visible_interval(memory)
        memory_id = memory.consent.memory_id
        if not starts <= at < ends or memory_id in revisions:
            raise GraphContractError("duplicate or time-ineligible memory")
        revisions[memory_id] = memory.consent.revision
    if revisions and next(iter(revisions)) != origin:
        raise GraphContractError("graph response does not begin at the requested origin")

    outgoing = {}
    seen_edges = set()
    for edge in result.edges:
        if (type(edge) is not Edge or edge.scope != scope or edge.evidence.observed_at > at
                or revisions.get(edge.origin) != edge.origin_revision
                or revisions.get(edge.target) != edge.target_revision
                or edge in seen_edges):
            raise GraphContractError("duplicate, ineligible or unbound graph edge")
        seen_edges.add(edge)
        outgoing.setdefault(edge.origin, []).append(edge.target)

    if not revisions:
        if result.truncated:
            raise GraphContractError("missing origin in truncated graph response")
        return

    distances = {origin: 0}
    frontier = deque([origin])
    while frontier:
        node = frontier.popleft()
        for target in outgoing.get(node, ()):
            if target not in distances:
                distances[target] = distances[node] + 1
                frontier.append(target)
    if (distances.keys() != revisions.keys()
            or any(distances[source] >= max_depth for source in outgoing)):
        raise GraphContractError("graph response exceeds the requested traversal")


@dataclass(frozen=True)
class RetentionReport:
    removed_revisions: int
    removed_edges: int


@dataclass(frozen=True)
class DeletionReport:
    removed_payloads: int
    removed_expired_revisions: int
    removed_consents: int
    removed_revocations: int
    removed_edges: int


class RecallFixture:
    contract = "writ-recall-graph-fixture/1"

    def __init__(self):
        self._memories = {}
        self._heads = {}
        self._archived = set()
        self._pending_removal = set()
        self._consents = {}
        self._revocations = {}
        self._deleted = set()
        self._deleted_consents = set()
        self._expired_revisions = {}
        self._purged_through = {}
        self._outgoing = {}

    def reconcile(self, memories=(), edges=()):
        """Import atomically and report whether visible authority state changed."""
        records = self._memories.copy()
        heads = self._heads.copy()
        consents = self._consents.copy()
        outgoing = self._outgoing.copy()
        for memory in sorted(memories, key=lambda value: value.key):
            scope, memory_id, revision = memory.key
            lineage = scope, memory_id
            if lineage in self._deleted:
                raise ValueError("deleted memory cannot be reimported")
            expired = self._expired_revisions.get(memory.key)
            if expired is not None:
                if expired != (memory.consent, memory.retained_until):
                    raise ValueError("conflicting expired memory revision")
                continue
            if memory.key in records:
                if records[memory.key] != memory:
                    raise ValueError("conflicting memory revision")
                continue
            if lineage in self._pending_removal:
                raise ValueError("memory has a pending removal")
            previous = heads.get(lineage)
            if previous is not None and previous.record_kind != memory.consent.record_kind:
                raise ValueError("a revision cannot change record kind")
            consent_key = scope, memory.consent.consent_id
            if consent_key in consents or consent_key in self._deleted_consents:
                raise ValueError("consent identifier is already bound")
            if min(memory.retained_until, memory.consent.expires_at) <= self._purged_through.get(scope, 0):
                raise ValueError("new memory revision is past its retention deadline")
            if revision != (previous.revision + 1 if previous else 1):
                raise ValueError("memory revisions must be contiguous")
            if previous and (memory.consent.subject_id != previous.subject_id
                             or memory.consent.evidence.observed_at < previous.evidence.observed_at):
                raise ValueError("supersession changes the subject or regresses observed time")
            records[memory.key] = memory
            heads[lineage] = memory.consent
            consents[consent_key] = memory.consent

        additions = {}
        for edge in edges:
            origin = edge.scope, edge.origin, edge.origin_revision
            target = edge.scope, edge.target, edge.target_revision
            if origin not in records or target not in records:
                raise ValueError("edge endpoints require exact revisions in the same scope")
            additions.setdefault(origin, set()).add(edge)
        for origin, new_edges in additions.items():
            outgoing[origin] = tuple(sorted(new_edges.union(outgoing.get(origin, ()))))
        changed = len(records) != len(self._memories) or outgoing != self._outgoing
        self._memories, self._heads, self._consents, self._outgoing = records, heads, consents, outgoing
        return changed

    def revoke_consent(self, scope, consent_id, revoked_at):
        require_scope(scope)
        timestamp(revoked_at)
        key = scope, consent_id
        consent = self._consents.get(key)
        if consent is None or revoked_at < consent.granted_at:
            raise ValueError("invalid consent revocation")
        previous = self._revocations.get(key)
        if previous is not None:
            if previous != revoked_at:
                raise ValueError("consent revocation is already recorded")
            return False
        self._revocations[key] = revoked_at
        return True

    def delete(self, scope, memory_id):
        require_scope(scope)
        lineage = scope, memory_id
        if self._heads.pop(lineage, None) is None and lineage not in self._deleted:
            raise ValueError("unknown memory")
        self._deleted.add(lineage)
        payloads_before = len(self._memories)
        expired_before = len(self._expired_revisions)
        consents_before = len(self._consents)
        revocations_before = len(self._revocations)
        self._memories = {key: value for key, value in self._memories.items() if key[:2] != lineage}
        self._expired_revisions = {
            key: value for key, value in self._expired_revisions.items() if key[:2] != lineage
        }
        for key, consent in tuple(self._consents.items()):
            if (consent.scope, consent.memory_id) == lineage:
                del self._consents[key]
                self._revocations.pop(key, None)
                self._deleted_consents.add(key)
        return DeletionReport(
            payloads_before - len(self._memories),
            expired_before - len(self._expired_revisions),
            consents_before - len(self._consents),
            revocations_before - len(self._revocations),
            self._remove_missing_edges(),
        )

    def purge_expired(self, scope: Scope, at: int) -> RetentionReport:
        """Permanently remove expired text and affected edges for exactly one scope."""
        require_scope(scope)
        timestamp(at)
        if at < self._purged_through.get(scope, 0):
            raise ValueError("retention sweep time cannot move backwards")
        expired = [
            key for key, memory in self._memories.items()
            if key[0] == scope and min(
                memory.retained_until, memory.consent.expires_at,
                self._revocations.get((scope, memory.consent.consent_id), memory.retained_until),
            ) <= at
        ]
        for key in expired:
            memory = self._memories.pop(key)
            self._expired_revisions[key] = memory.consent, memory.retained_until
        self._purged_through[scope] = at
        return RetentionReport(len(expired), self._remove_missing_edges())

    def _remove_missing_edges(self):
        removed = 0
        for origin, edges in tuple(self._outgoing.items()):
            kept = ()
            if origin in self._memories:
                kept = tuple(edge for edge in edges
                             if (edge.scope, edge.target, edge.target_revision) in self._memories)
            if kept:
                self._outgoing[origin] = kept
            else:
                del self._outgoing[origin]
            removed += len(edges) - len(kept)
        return removed

    def get(self, scope, memory_id, at):
        """Look up an exact scope at a trusted fixture time."""
        require_scope(scope)
        timestamp(at)
        head = self._heads.get((scope, memory_id))
        memory = self._memories.get((scope, memory_id, head.revision)) if head else None
        if memory is not None:
            starts, ends = self._current_visibility(memory)
            if starts <= at < ends:
                return memory
        return None

    def _current_visibility(self, memory):
        consent = memory.consent
        starts, ends = visible_interval(memory)
        lineage = (memory.consent.scope, memory.consent.memory_id)
        if lineage in self._archived or lineage in self._pending_removal:
            return starts, starts
        return starts, min(ends, self._revocations.get((consent.scope, consent.consent_id), ends))

    def has_visible_edge(self, edge, at):
        """Check a single edge against current visible endpoints and exact provenance."""
        origin = self.get(edge.scope, edge.origin, at)
        target = self.get(edge.scope, edge.target, at)
        return (origin is not None and target is not None and edge.evidence.observed_at <= at
                and edge in self._outgoing.get(origin.key, ())
                and edge.target_revision == target.consent.revision)

    def visible_edge_prefix(self, scope, memory_id, at, limit):
        source = self.get(scope, memory_id, at)
        if source is None:
            return ()
        result = []
        for edge in self._outgoing.get(source.key, ()):
            if len(result) == limit:
                break
            target = self.get(scope, edge.target, at)
            if (target is not None and target.consent.revision == edge.target_revision
                    and edge.evidence.observed_at <= at):
                result.append(edge)
        return tuple(result)

    def walk(self, scope, origin, at, *, max_depth, max_nodes, max_edges):
        """Return currently visible heads and edges bounded by depth, nodes and inspected edges."""
        validate_walk(scope, origin, at, max_depth, max_nodes, max_edges)
        first = self.get(scope, origin, at)
        if first is None:
            return Walk((), (), False)
        queue = deque([(first, 0)])
        found = {first.key: first}
        links = []
        inspected = 0
        truncated = False
        while queue:
            memory, depth = queue.popleft()
            if depth == max_depth:
                continue
            for edge in self._outgoing.get(memory.key, ()):
                if inspected == max_edges:
                    truncated = True
                    break
                inspected += 1
                target = self.get(scope, edge.target, at)
                if target is None or target.consent.revision != edge.target_revision or edge.evidence.observed_at > at:
                    continue
                if target.key not in found:
                    if len(found) == max_nodes:
                        truncated = True
                        continue
                    found[target.key] = target
                    queue.append((target, depth + 1))
                links.append(edge)
        return Walk(tuple(found.values()), tuple(links), truncated)


def require_scope(scope):
    if type(scope) is not Scope:
        raise ValueError("expected an exact tenant and project scope")


def validate_walk(scope, origin, at, max_depth, max_nodes, max_edges):
    require_scope(scope)
    identifier(origin)
    for value in (at, max_depth, max_nodes, max_edges):
        timestamp(value)
    if max_nodes == 0:
        raise ValueError("node budget must include the origin")
