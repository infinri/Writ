"""Read and replace payload-free Recall topology through Neo4j Query API v2."""

from base64 import b64encode
from collections import defaultdict, deque
from dataclasses import asdict
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json

from projection_fixture import Projection, ViewBinding
from projection_snapshot import ProjectionNode, ProjectionSnapshot
from recall_fixture import Edge, GraphContractError, GraphUnavailable, Provenance, Scope, Walk, digest, validate_walk

MAX_WIRE_BYTES = 16 * 1024 * 1024

_SCOPE_CONSTRAINT = """
CREATE CONSTRAINT writ_recall_scope IF NOT EXISTS
FOR (slot:WritRecallScope) REQUIRE (slot.tenant, slot.project) IS UNIQUE
"""

_PUBLISH = """
MERGE (slot:WritRecallScope {tenant: $tenant, project: $project})
ON CREATE SET slot.serial = 0, slot.revision = -1
SET slot.serial = slot.serial + 1
WITH slot, coalesce(slot.digest = $digest, false) AS same
WHERE same
   OR (slot.revision = -1 AND $previous IS NULL)
   OR (slot.store_id = $store_id AND slot.revision = $previous
       AND slot.revision <= $revision
       AND slot.observed_at <= $observed_at
       AND (slot.revision < $revision OR slot.observed_at < $observed_at))
CALL (slot, same) {
    WITH slot, same WHERE NOT same
    OPTIONAL MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(old:WritRecallNode)
    WITH slot, collect(old) AS old_nodes
    FOREACH (old IN old_nodes | DETACH DELETE old)
    SET slot.store_id = $store_id, slot.revision = $revision,
        slot.observed_at = $observed_at, slot.digest = $digest
    WITH slot
    CALL (slot) {
        UNWIND $nodes AS item
        CREATE (slot)-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode)
        SET node = item
    }
    CALL (slot) {
        UNWIND $edges AS item
        MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode {memory_id: item.origin})
        MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(target:WritRecallNode {memory_id: item.target})
        CREATE (source)-[relation:WRIT_RECALL_EDGE]->(target)
        SET relation = item
    }
}
"""

_RETAINED = """
WITH slot, slot.store_id AS store_id, slot.revision AS revision,
     slot.observed_at AS observed_at, slot.digest AS digest
CALL (slot) {
    MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode)
    WITH node LIMIT $node_limit
    RETURN collect(properties(node)) AS nodes
}
CALL (slot) {
    MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode)
          -[relation:WRIT_RECALL_EDGE]->(target:WritRecallNode)
          <-[:WRIT_RECALL_CONTAINS]-(slot)
    WITH source, target, relation LIMIT $edge_limit
    RETURN collect(CASE WHEN relation.origin = source.memory_id AND relation.target = target.memory_id
        THEN properties(relation) ELSE {} END) AS edges
}
RETURN store_id, revision, observed_at, digest, nodes, edges
"""

_PUBLISH += _RETAINED
_READ = """
MATCH (slot:WritRecallScope {tenant: $tenant, project: $project})
WHERE slot.observed_at <= $at
""" + _RETAINED

_ORIGIN = """
MATCH (slot:WritRecallScope {tenant: $tenant, project: $project})
WHERE slot.observed_at <= $at
OPTIONAL MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode {memory_id: $origin})
WHERE node.visible_from <= $at AND $at < node.visible_until
RETURN slot.tenant, slot.project, slot.store_id, slot.revision,
       slot.observed_at, slot.digest, node.revision
"""

_ADJACENCY = """
MATCH (slot:WritRecallScope {tenant: $tenant, project: $project,
       store_id: $store_id, revision: $revision, observed_at: $observed_at, digest: $digest})
      -[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode {memory_id: $origin, revision: $origin_revision})
WHERE source.visible_from <= $at AND $at < source.visible_until
CALL (slot, source) {
    MATCH (source)-[edge:WRIT_RECALL_EDGE]->(target:WritRecallNode)<-[:WRIT_RECALL_CONTAINS]-(slot)
    WHERE target.visible_from <= $at AND $at < target.visible_until AND edge.observed_at <= $at
    WITH source, edge, target
    ORDER BY target.memory_id, edge.target_revision, edge.relation, edge.source_id,
             edge.evidence_sha256, edge.observed_at
    LIMIT $limit
    RETURN collect(CASE WHEN edge.origin = source.memory_id AND edge.target = target.memory_id
        THEN properties(edge) ELSE {} END) AS edges
}
RETURN edges
"""


def _wire_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


class LocalNeo4jQueryApi:
    """Query API client for an isolated loopback Neo4j instance."""

    def __init__(self, port, user, password, *, timeout=5):
        if type(port) is not int or not 1 <= port <= 65535 or ":" in user:
            raise ValueError("invalid local Neo4j endpoint or account")
        self._port = port
        self._authorization = "Basic " + b64encode(f"{user}:{password}".encode()).decode("ascii")
        self._timeout = timeout

    def __call__(self, statement, parameters):
        encoded = _wire_json({"statement": statement, "parameters": parameters})
        if len(encoded) > MAX_WIRE_BYTES:
            raise GraphUnavailable("Neo4j request exceeds the local limit")
        connection = HTTPConnection("127.0.0.1", self._port, timeout=self._timeout)
        try:
            connection.request("POST", "/db/neo4j/query/v2", body=encoded, headers={
                "Authorization": self._authorization, "Content-Type": "application/json",
                "Accept": "application/json",
            })
            response = connection.getresponse()
            if response.status != 202:
                raise GraphUnavailable("Neo4j Query API refused the request")
            raw = response.read(MAX_WIRE_BYTES + 1)
            if len(raw) > MAX_WIRE_BYTES:
                raise GraphUnavailable("Neo4j response exceeds the local limit")
            result = json.loads(raw)
            if type(result) is not dict or result.get("errors"):
                raise GraphUnavailable("Neo4j query failed")
            rows = result["data"]["values"]
            if type(rows) is not list or any(type(row) is not list for row in rows):
                raise GraphUnavailable("Neo4j Query API returned invalid rows")
            return rows
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            raise GraphUnavailable("Neo4j Query API unavailable") from error
        finally:
            connection.close()


def _scope(scope):
    return {"tenant": scope.tenant, "project": scope.project}


def _edge_row(edge):
    return {
        "origin": edge.origin, "origin_revision": edge.origin_revision,
        "target": edge.target, "target_revision": edge.target_revision,
        "relation": edge.relation, **asdict(edge.evidence),
    }


def _decode_edge(scope, row):
    if type(row) is not dict or row.keys() != {
        "origin", "origin_revision", "target", "target_revision", "relation",
        "source_id", "evidence_sha256", "observed_at",
    }:
        raise GraphContractError("invalid retained edge properties")
    return Edge(
        scope, row["origin"], row["origin_revision"], row["target"], row["target_revision"],
        row["relation"], Provenance(row["source_id"], row["evidence_sha256"], row["observed_at"]),
    )


def _snapshot_rows(snapshot, node_limit, edge_limit):
    if type(snapshot) is not ProjectionSnapshot or type(snapshot.binding) is not ViewBinding:
        raise GraphContractError("expected an exact Neo4j projection snapshot")
    if (type(snapshot.observed_at) is not int or not 0 <= snapshot.observed_at < 2**63
            or snapshot.binding.revision >= 2**63
            or type(snapshot.nodes) is not tuple or type(snapshot.edges) is not tuple
            or len(snapshot.nodes) > node_limit or len(snapshot.edges) > edge_limit):
        raise GraphContractError("Neo4j projection snapshot exceeds its contract bounds")
    nodes = {}
    for node in snapshot.nodes:
        if (type(node) is not ProjectionNode or node.memory_id in nodes
                or max(node.revision, node.visible_until) >= 2**63
                or node.visible_until <= snapshot.observed_at):
            raise GraphContractError("invalid or duplicate projected node")
        nodes[node.memory_id] = node

    edges = set()
    for edge in snapshot.edges:
        if type(edge) is not Edge or edge.scope != snapshot.binding.scope or edge in edges:
            raise GraphContractError("invalid or duplicate projected edge")
        source, target = nodes.get(edge.origin), nodes.get(edge.target)
        if (source is None or target is None or edge.origin_revision != source.revision
                or edge.target_revision != target.revision
                or max(snapshot.observed_at, source.visible_from, target.visible_from,
                       edge.evidence.observed_at) >= min(source.visible_until, target.visible_until)):
            raise GraphContractError("projected edge lacks current revision-bound endpoints")
        edges.add(edge)

    return {
        **_scope(snapshot.binding.scope), "store_id": snapshot.binding.store_id,
        "revision": snapshot.binding.revision, "observed_at": snapshot.observed_at,
        "nodes": [asdict(node) for node in sorted(nodes.values(), key=lambda node: node.memory_id)],
        "edges": [_edge_row(edge) for edge in sorted(edges)],
    }


def _snapshot_digest(rows):
    return sha256(b"writ-neo4j-recall-projection/1\0" + _wire_json(rows)).hexdigest()


def _retained_snapshot(scope, rows, node_limit, edge_limit):
    try:
        (store_id, revision, observed_at, digest, raw_nodes, raw_edges), = rows
        if type(raw_nodes) is not list or type(raw_edges) is not list:
            raise ValueError("expected Neo4j projection row collections")
        binding = ViewBinding(scope, store_id, revision)
        snapshot = ProjectionSnapshot(
            binding, observed_at, tuple(ProjectionNode(**node) for node in raw_nodes),
            tuple(_decode_edge(scope, edge) for edge in raw_edges),
        )
        normalized = _snapshot_rows(snapshot, node_limit, edge_limit)
    except (KeyError, TypeError, ValueError) as error:
        raise GraphContractError("invalid Neo4j projection response") from error
    if _snapshot_digest(normalized) != digest:
        raise GraphUnavailable("Neo4j retained topology differs from its checkpoint")
    return snapshot, digest


class Neo4jGraphPort:
    """Neo4j topology with authority-owned content validation."""

    def __init__(self, query, authority, *, node_limit=10_000, edge_limit=40_000):
        if (type(node_limit) is not int or type(edge_limit) is not int
                or not 1 <= node_limit <= 100_000 or not 1 <= edge_limit <= 100_000):
            raise ValueError("invalid Neo4j projection limits")
        self._query = query
        self._authority = authority
        self._node_limit = node_limit
        self._edge_limit = edge_limit

    def initialize_schema(self):
        """Run once using the caller's migration authority."""
        self._query(_SCOPE_CONSTRAINT, {})

    def _readback_limits(self):
        return {"node_limit": self._node_limit + 1, "edge_limit": self._edge_limit + 1}

    def publish(self, snapshot, *, previous=None):
        rows = _snapshot_rows(snapshot, self._node_limit, self._edge_limit)
        if previous is not None:
            if (type(previous) is not ViewBinding or previous.scope != snapshot.binding.scope
                    or previous.store_id != snapshot.binding.store_id or previous.revision >= 2**63):
                raise GraphContractError("Neo4j publication has a different prior scope or store")
        digest = _snapshot_digest(rows)
        updated = self._query(_PUBLISH, {
            **rows, "digest": digest, "previous": previous.revision if previous is not None else None,
            **self._readback_limits(),
        })
        if not updated:
            raise GraphUnavailable("Neo4j projection publication conflicts with the current watermark")
        retained, retained_digest = _retained_snapshot(
            snapshot.binding.scope, updated, self._node_limit, self._edge_limit,
        )
        if retained_digest != digest:
            raise GraphUnavailable("Neo4j retained projection differs from the published snapshot")
        return retained.binding

    def verify_restore_candidate(self, authority_checkpoint, observed_at, expected_digest):
        """Verify both staged stores against independently retained coordinator values."""
        digest(expected_digest)
        authority = self._authority.restore_projection_snapshot(
            authority_checkpoint, observed_at, max_nodes=self._node_limit, max_edges=self._edge_limit,
        )
        if _snapshot_digest(_snapshot_rows(authority, self._node_limit, self._edge_limit)) != expected_digest:
            raise GraphUnavailable("staged Recall authority differs from the graph checkpoint")
        scope = authority.binding.scope
        rows = self._query(_READ, {**_scope(scope), "at": 2**63 - 1, **self._readback_limits()})
        if not rows:
            raise GraphUnavailable("staged Neo4j projection unavailable")
        _, retained_digest = _retained_snapshot(scope, rows, self._node_limit, self._edge_limit)
        if retained_digest != expected_digest:
            raise GraphUnavailable("staged Neo4j projection differs from the graph checkpoint")

    def read(self, scope, origin, at, *, max_depth, max_nodes, max_edges):
        validate_walk(scope, origin, at, max_depth, max_nodes, max_edges)
        rows = self._query(_READ, {
            **_scope(scope), "at": min(at, 2**63 - 1), **self._readback_limits(),
        })
        if not rows:
            raise GraphUnavailable("Neo4j scoped projection unavailable at the read time")
        snapshot, _ = _retained_snapshot(scope, rows, self._node_limit, self._edge_limit)
        if snapshot.observed_at > at:
            raise GraphContractError("projection is newer than the read")
        binding = snapshot.binding

        view = self._authority.read_view(scope, at)
        if view.binding != binding or view.at != at:
            raise GraphUnavailable("Neo4j projection does not match the current authority")
        return Projection(binding, _walk(snapshot, view, origin, at, max_depth, max_nodes, max_edges))


class Neo4jBoundedGraphPort(Neo4jGraphPort):
    """Bound graph replies by walking exact, independently verified adjacency prefixes."""

    def read(self, scope, origin, at, *, max_depth, max_nodes, max_edges):
        validate_walk(scope, origin, at, max_depth, max_nodes, max_edges)
        if max_nodes > self._node_limit or max_edges > self._edge_limit:
            raise GraphContractError("Neo4j walk exceeds the configured projection limits")
        parameters = {**_scope(scope), "at": min(at, 2**63 - 1), "origin": origin}
        rows = self._query(_ORIGIN, parameters)
        if not rows:
            raise GraphUnavailable("Neo4j scoped projection unavailable at the read time")
        try:
            (tenant, project, store_id, revision, observed_at, checkpoint, origin_revision), = rows
            binding = ViewBinding(Scope(tenant, project), store_id, revision)
            digest(checkpoint)
            if (binding.scope != scope or type(observed_at) is not int or not 0 <= observed_at <= at
                    or (origin_revision is not None and (type(origin_revision) is not int or origin_revision <= 0))):
                raise ValueError("unexpected projection watermark or origin")
        except (TypeError, ValueError) as error:
            raise GraphContractError("invalid Neo4j scoped origin response") from error

        view = self._authority.read_view(scope, at)
        if view.binding != binding or view.at != at:
            raise GraphUnavailable("Neo4j projection does not match the current authority")
        first = view.get(origin)
        if (first.consent.revision if first is not None else None) != origin_revision:
            raise GraphUnavailable("Neo4j origin differs from the current authority")
        if first is None:
            return Projection(binding, Walk((), (), False))
        parameters.update(store_id=store_id, revision=revision, observed_at=observed_at, digest=checkpoint)
        return Projection(binding, self._bounded_walk(
            parameters, view, first, max_depth=max_depth, max_nodes=max_nodes, max_edges=max_edges,
        ))

    def _bounded_walk(self, parameters, view, first, *, max_depth, max_nodes, max_edges):
        found = {first.consent.memory_id: first}
        frontier = deque([(first, 0)])
        edges = []
        remaining = max_edges
        truncated = False
        while frontier:
            source, depth = frontier.popleft()
            if depth == max_depth:
                continue
            origin = source.consent.memory_id
            candidates = self._checked_adjacency(
                {**parameters, "origin": origin, "origin_revision": source.consent.revision,
                 "limit": remaining + 1},
                view,
            )
            for edge in candidates[:remaining]:
                if edge.target not in found:
                    if len(found) == max_nodes:
                        truncated = True
                        continue
                    target = view.get(edge.target)
                    if target is None or target.consent.revision != edge.target_revision:
                        raise GraphContractError("Neo4j endpoint differs from the current authority")
                    found[edge.target] = target
                    frontier.append((target, depth + 1))
                edges.append(edge)
            if len(candidates) > remaining:
                truncated = True
                break
            remaining -= len(candidates)
        return Walk(tuple(found.values()), tuple(edges), truncated)

    def _checked_adjacency(self, parameters, view):
        rows = self._query(_ADJACENCY, parameters)
        if not rows:
            raise GraphUnavailable("Neo4j projection changed during the walk")
        try:
            [raw_edges], = rows
            if type(raw_edges) is not list or len(raw_edges) > parameters["limit"]:
                raise ValueError("Neo4j adjacency exceeds the requested limit")
            candidates = tuple(_decode_edge(view.binding.scope, row) for row in raw_edges)
        except (KeyError, TypeError, ValueError) as error:
            raise GraphContractError("invalid Neo4j adjacency response") from error
        if candidates != view.visible_edge_prefix(parameters["origin"], parameters["limit"]):
            raise GraphUnavailable("Neo4j adjacency differs from the current authority")
        return candidates


def _walk(snapshot, view, origin, at, max_depth, max_nodes, max_edges):
    visible = {node.memory_id: node for node in snapshot.nodes if node.visible_from <= at < node.visible_until}
    origins = defaultdict(list)
    for edge in sorted(snapshot.edges):
        if edge.origin in visible and edge.target in visible and edge.evidence.observed_at <= at:
            origins[edge.origin].append(edge)
    first = view.get(origin)
    if origin not in visible:
        if first is not None:
            raise GraphContractError("Neo4j omitted the authoritative origin")
        return Walk((), (), False)
    if first is None or first.consent.revision != visible[origin].revision:
        raise GraphContractError("Neo4j origin differs from the current authority")

    found, edges = {origin: first}, []
    frontier = deque([(origin, 0)])
    truncated = False
    inspected = 0
    while frontier:
        source, depth = frontier.popleft()
        if depth == max_depth:
            continue
        for edge in origins[source]:
            if inspected == max_edges:
                return Walk(tuple(found.values()), tuple(edges), True)
            inspected += 1
            if edge.target not in found and len(found) == max_nodes:
                truncated = True
                continue
            if view.has_edge(edge) is not True:
                raise GraphContractError("Neo4j edge differs from the current authority")
            if edge.target not in found:
                memory = view.get(edge.target)
                if memory is None or memory.consent.revision != edge.target_revision:
                    raise GraphContractError("Neo4j endpoint differs from the current authority")
                found[edge.target] = memory
                frontier.append((edge.target, depth + 1))
            edges.append(edge)
    return Walk(tuple(found.values()), tuple(edges), truncated)
