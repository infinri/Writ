"""Read contracts for a Recall projection backed by authoritative state."""

from dataclasses import dataclass
from typing import Protocol

from recall_fixture import (
    AdvisoryWalk, Edge, GraphContractError, GraphUnavailable, Memory, Scope, Walk,
    identifier, timestamp, validate_walk, validate_walk_result,
)


@dataclass(frozen=True)
class ViewBinding:
    scope: Scope
    store_id: str
    revision: int

    def __post_init__(self):
        if type(self.scope) is not Scope:
            raise ValueError("expected exact view scope")
        identifier(self.store_id)
        timestamp(self.revision)


@dataclass(frozen=True)
class Projection:
    binding: ViewBinding
    result: Walk


class ProjectionReadPort(Protocol):
    def read(self, scope: Scope, origin: str, at: int, *, max_depth: int,
             max_nodes: int, max_edges: int) -> Projection: ...


class AuthoritativeView(Protocol):
    binding: ViewBinding
    at: int

    def get(self, memory_id: str) -> Memory | None: ...
    def has_edge(self, edge: Edge) -> bool: ...


class AuthorityReadPort(Protocol):
    def read_view(self, scope: Scope, at: int) -> AuthoritativeView: ...


def projected_advisory_walk(projection: ProjectionReadPort, authority: AuthorityReadPort,
                           scope: Scope, origin: str, at: int, *, max_depth: int,
                           max_nodes: int, max_edges: int) -> AdvisoryWalk:
    """Read a projection, then verify it against one fresh authoritative view."""
    validate_walk(scope, origin, at, max_depth, max_nodes, max_edges)
    unavailable = AdvisoryWalk(False, Walk((), (), False))
    try:
        candidate = projection.read(scope, origin, at, max_depth=max_depth,
                                    max_nodes=max_nodes, max_edges=max_edges)
        if (type(candidate) is not Projection or type(candidate.binding) is not ViewBinding
                or candidate.binding.scope != scope):
            raise GraphContractError("projection did not bind the requested scope")
        validate_walk_result(candidate.result, scope, origin, at, max_depth, max_nodes, max_edges)
        view = authority.read_view(scope, at)
        if type(view.binding) is not ViewBinding or view.binding.scope != scope or view.at != at:
            raise GraphContractError("authority returned a different scope or read time")
        if view.binding != candidate.binding:
            return unavailable
        result = candidate.result
        projected_origin = result.memories[0] if result.memories else None
        if view.get(origin) != projected_origin:
            raise GraphContractError("projection origin differs from authoritative visibility")
        for memory in result.memories[1:]:
            if view.get(memory.consent.memory_id) != memory:
                raise GraphContractError("projection memory differs from authoritative visibility")
        if any(view.has_edge(edge) is not True for edge in result.edges):
            raise GraphContractError("projection edge differs from authoritative evidence")
    except GraphUnavailable:
        return unavailable
    return AdvisoryWalk(True, result)
