"""Offline operator previews and exact-state cleanup for one Recall scope."""

from copy import deepcopy
from dataclasses import dataclass
from threading import RLock

from projection_fixture import Projection, ViewBinding
from recall_fixture import DeletionReport, RecallFixture, RetentionReport, Scope, identifier, timestamp


@dataclass(frozen=True)
class RetentionPlan:
    scope: Scope
    store_id: str
    revision: int
    at: int
    report: RetentionReport


@dataclass(frozen=True)
class DeletionPlan:
    scope: Scope
    store_id: str
    revision: int
    memory_id: str


@dataclass(frozen=True)
class DeletionPreview:
    plan: DeletionPlan
    impact: DeletionReport


@dataclass(frozen=True)
class CleanupReceipt:
    plan: RetentionPlan | DeletionPlan
    committed_revision: int


def validate_cleanup_plan(plan, scope, store_id):
    if (type(plan) not in (RetentionPlan, DeletionPlan) or plan.scope != scope
            or plan.store_id != store_id):
        raise ValueError("cleanup plan differs from the management scope or store")
    timestamp(plan.revision)
    if type(plan) is RetentionPlan:
        timestamp(plan.at)
        if type(plan.report) is not RetentionReport:
            raise ValueError("expected exact retention impact")
        timestamp(plan.report.removed_revisions)
        timestamp(plan.report.removed_edges)
    else:
        identifier(plan.memory_id)


@dataclass(frozen=True)
class RecallReadView:
    binding: ViewBinding
    at: int
    _graph: RecallFixture

    def get(self, memory_id):
        return self._graph.get(self.binding.scope, memory_id, self.at)

    def has_edge(self, edge):
        return edge.scope == self.binding.scope and self._graph.has_visible_edge(edge, self.at)

    def visible_edge_prefix(self, memory_id, limit):
        return self._graph.visible_edge_prefix(self.binding.scope, memory_id, self.at, limit)


class RecallManagement:
    """In-memory workflow fixture for an already selected scope."""

    def __init__(self, scope, store_id):
        if type(scope) is not Scope:
            raise ValueError("expected an exact Recall scope")
        identifier(store_id)
        self._scope = scope
        self._store_id = store_id
        self._graph = RecallFixture()
        self._lock = RLock()
        self._revision = 0
        self._receipts = {}
        self._visibility_history = []
        self._removal_history = []
        self._source_reviews = []
        self._capture_history = []
        self._correction_history = []

    @property
    def revision(self):
        with self._lock:
            return self._revision

    def get(self, memory_id, at):
        with self._lock:
            return self._graph.get(self._scope, memory_id, at)

    def read_view(self, scope, at):
        if scope != self._scope:
            raise ValueError("read view differs from the management scope")
        timestamp(at)
        with self._lock:
            return RecallReadView(ViewBinding(self._scope, self._store_id, self._revision),
                                  at, deepcopy(self._graph))

    def read(self, scope, origin, at, *, max_depth, max_nodes, max_edges):
        if scope != self._scope:
            raise ValueError("projection differs from the management scope")
        with self._lock:
            binding = ViewBinding(self._scope, self._store_id, self._revision)
            result = self._graph.walk(scope, origin, at, max_depth=max_depth,
                                      max_nodes=max_nodes, max_edges=max_edges)
            return Projection(binding, result)

    def reconcile(self, memories=(), edges=()):
        memories, edges = tuple(memories), tuple(edges)
        if (any(memory.consent.scope != self._scope for memory in memories)
                or any(edge.scope != self._scope for edge in edges)):
            raise ValueError("import differs from the management scope")
        with self._lock:
            if self._source_reviews and edges:
                from reconcile_source import edge_fences, erased_edge
                fences = edge_fences(self._source_reviews)
                if any(erased_edge(fences, edge) for edge in edges):
                    raise ValueError("edge refers to erased knowledge evidence")
            if self._graph.reconcile(memories, edges):
                self._revision += 1

    def revoke(self, consent_id, revoked_at):
        identifier(consent_id)
        with self._lock:
            if self._graph.revoke_consent(self._scope, consent_id, revoked_at):
                self._revision += 1

    def preview_retention(self, at):
        timestamp(at)
        with self._lock:
            report = deepcopy(self._graph).purge_expired(self._scope, at)
            return RetentionPlan(self._scope, self._store_id, self._revision, at, report)

    def preview_deletion(self, memory_id):
        return self.inspect_deletion(memory_id).plan

    def inspect_deletion(self, memory_id):
        identifier(memory_id)
        with self._lock:
            impact = deepcopy(self._graph).delete(self._scope, memory_id)
            plan = DeletionPlan(self._scope, self._store_id, self._revision, memory_id)
            return DeletionPreview(plan, impact)

    def apply_cleanup(self, plan):
        validate_cleanup_plan(plan, self._scope, self._store_id)
        with self._lock:
            if plan in self._receipts:
                return self._receipts[plan]
            if plan.revision != self._revision:
                raise ValueError("cleanup preview is stale")

            if type(plan) is RetentionPlan:
                if plan != self.preview_retention(plan.at):
                    raise ValueError("retention impact differs from the preview")
                self._graph.purge_expired(self._scope, plan.at)
            else:
                if (self._scope, plan.memory_id) in self._graph._pending_removal:
                    raise ValueError("memory has a pending managed removal")
                self._graph.delete(self._scope, plan.memory_id)
            self._revision += 1
            result = CleanupReceipt(plan, self._revision)
            self._receipts[plan] = result
            return result
