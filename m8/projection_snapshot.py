"""Materialize revision-bound Recall topology without exporting memory text."""

from dataclasses import dataclass

from projection_fixture import ViewBinding
from recall_fixture import Edge, GraphUnavailable, identifier, timestamp


@dataclass(frozen=True)
class ProjectionNode:
    memory_id: str
    revision: int
    visible_from: int
    visible_until: int

    def __post_init__(self):
        identifier(self.memory_id)
        for value in (self.revision, self.visible_from, self.visible_until):
            timestamp(value)
        if self.revision == 0 or self.visible_until <= self.visible_from:
            raise ValueError("invalid projection node revision or visibility interval")


@dataclass(frozen=True)
class ProjectionSnapshot:
    binding: ViewBinding
    observed_at: int
    nodes: tuple[ProjectionNode, ...]
    edges: tuple[Edge, ...]


class ProjectionLimitExceeded(GraphUnavailable):
    """The full pinned topology exceeded the caller's projection budget."""
