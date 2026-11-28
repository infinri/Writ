"""Offline Recall graph fixture. All scope, consent and evidence inputs are synthetic."""

from collections import deque
from dataclasses import dataclass
import hashlib
import re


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
        identifier(self.source_id)
        timestamp(self.observed_at)
        if type(self.evidence_sha256) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", self.evidence_sha256):
            raise ValueError("expected a canonical catalog evidence digest")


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

    def __post_init__(self):
        for value in (self.consent_id, self.subject_id, self.memory_id):
            identifier(value)
        timestamp(self.revision)
        timestamp(self.granted_at)
        timestamp(self.expires_at)
        digest(self.content_sha256)
        if (type(self.scope) is not Scope or type(self.evidence) is not Provenance
                or self.revision == 0 or self.granted_at >= self.expires_at):
            raise ValueError("invalid consent binding or lifetime")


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


class RecallFixture:
    contract = "writ-recall-graph-fixture/1"

    def __init__(self):
        self._memories = {}
        self._heads = {}
        self._consents = {}
        self._revocations = {}
        self._deleted = set()
        self._outgoing = {}

    def reconcile(self, memories=(), edges=()):
        """Import contiguous revisions and revision-bound edges atomically."""
        records = self._memories.copy()
        heads = self._heads.copy()
        consents = self._consents.copy()
        outgoing = self._outgoing.copy()
        for memory in sorted(memories, key=lambda value: value.key):
            scope, memory_id, revision = memory.key
            lineage = scope, memory_id
            if lineage in self._deleted:
                raise ValueError("deleted memory cannot be reimported")
            if memory.key in records:
                if records[memory.key] != memory:
                    raise ValueError("conflicting memory revision")
                continue
            previous = heads.get(lineage)
            consent_key = scope, memory.consent.consent_id
            if consent_key in consents:
                raise ValueError("consent identifier is already bound")
            if revision != (previous.consent.revision + 1 if previous else 1):
                raise ValueError("memory revisions must be contiguous")
            if previous and (memory.consent.subject_id != previous.consent.subject_id
                             or memory.consent.evidence.observed_at < previous.consent.evidence.observed_at):
                raise ValueError("supersession changes the subject or regresses observed time")
            records[memory.key] = memory
            heads[lineage] = memory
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
        self._memories, self._heads, self._consents, self._outgoing = records, heads, consents, outgoing

    def revoke_consent(self, scope, consent_id, revoked_at):
        timestamp(revoked_at)
        key = scope, consent_id
        consent = self._consents.get(key)
        if consent is None or revoked_at < consent.granted_at:
            raise ValueError("invalid consent revocation")
        if key in self._revocations and self._revocations[key] != revoked_at:
            raise ValueError("consent revocation is already recorded")
        self._revocations[key] = revoked_at

    def delete(self, scope, memory_id):
        lineage = scope, memory_id
        if self._heads.pop(lineage, None) is None and lineage not in self._deleted:
            raise ValueError("unknown memory")
        self._deleted.add(lineage)
        self._memories = {key: value for key, value in self._memories.items() if key[:2] != lineage}
        self._outgoing = {
            key: tuple(edge for edge in edges if (edge.scope, edge.target) != lineage)
            for key, edges in self._outgoing.items() if key[:2] != lineage
        }

    def get(self, scope, memory_id, at):
        """Look up an exact scope at a trusted fixture time."""
        if type(scope) is not Scope:
            raise ValueError("expected an exact tenant and project scope")
        timestamp(at)
        memory = self._heads.get((scope, memory_id))
        if memory is not None:
            consent = memory.consent
            end = min(consent.expires_at, memory.retained_until,
                      self._revocations.get((scope, consent.consent_id), consent.expires_at))
            if max(consent.granted_at, consent.evidence.observed_at) <= at < end:
                return memory
        return None

    def walk(self, scope, origin, at, *, max_depth, max_nodes, max_edges):
        """Return currently visible heads and edges bounded by depth, nodes and inspected edges."""
        for value in (max_depth, max_nodes, max_edges):
            timestamp(value)
        if max_nodes == 0:
            raise ValueError("node budget must include the origin")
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
