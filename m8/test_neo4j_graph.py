"""Conventional tests for the Neo4j projection and independent authority boundary."""

from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from benchmark_graph import workload
from durable_recall import SQLiteRecall
from neo4j_graph import LocalNeo4jQueryApi, Neo4jGraphPort, _snapshot_digest, _snapshot_rows
from projection_fixture import ViewBinding, projected_advisory_walk
from recall_fixture import GraphContractError, GraphUnavailable, Scope, Walk


class Neo4jGraphPortTests(unittest.TestCase):
    def setUp(self):
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.scope, self.names, self.memories, self.edges = workload(4, f"test-{uuid4().hex}")
        path = Path(self.root.name) / "recall.sqlite"
        self.authority = SQLiteRecall.create(path, self.scope, "store")
        self.authority.reconcile(0, self.memories, self.edges)
        self.binding = ViewBinding(self.scope, "store", 1)
        self.snapshot = self.snapshot_at(self.binding)
        rows = _snapshot_rows(self.snapshot, 4, 4)
        self.response = [[
            self.binding.store_id, self.binding.revision, self.snapshot.observed_at,
            _snapshot_digest(rows), rows["nodes"], rows["edges"],
        ]]

    def snapshot_at(self, binding, at=8):
        return self.authority.projection_snapshot(binding, at, max_nodes=4, max_edges=4)

    def walk(self, graph, *, scope=None, at=8):
        return projected_advisory_walk(
            graph, self.authority, scope or self.scope, self.names[0], at,
            max_depth=2, max_nodes=3, max_edges=3,
        )

    def test_projected_memory_is_hydrated_from_current_authority(self):
        def answer(_statement, parameters):
            self.assertEqual(parameters["tenant"], self.scope.tenant)
            self.assertEqual(parameters["project"], self.scope.project)
            self.assertEqual(parameters["at"], 8)
            return self.response

        graph = Neo4jGraphPort(answer, self.authority, node_limit=4, edge_limit=4)
        result = self.walk(graph)
        self.assertTrue(result.available)
        self.assertEqual(result.result, Walk(tuple(self.memories[:3]), tuple(self.edges[:2]), False))
        self.assertNotIn(self.memories[0].text, repr(self.response))

        self.authority.revoke(1, self.memories[1].consent.consent_id, 8)
        self.assertFalse(self.walk(graph).available)

    def test_invalid_topology_and_outage_never_release_derived_results(self):
        graph = Neo4jGraphPort(lambda _statement, _parameters: self.response, self.authority)
        self.response[0][3] = "0" * 64
        self.assertFalse(self.walk(graph).available)
        self.response[0][4][0]["revision"] = 2
        with self.assertRaises(GraphContractError):
            self.walk(graph)

        def unavailable(_statement, _parameters):
            raise GraphUnavailable("offline")

        missing = self.walk(Neo4jGraphPort(unavailable, self.authority))
        self.assertFalse(missing.available)
        self.assertEqual(missing.result, Walk((), (), False))

    def test_publish_refuses_wrong_scope_and_edges_before_query(self):
        def unexpected_query(_statement, _parameters):
            self.fail("invalid projection reached Neo4j")

        graph = Neo4jGraphPort(unexpected_query, self.authority)
        with self.assertRaises(GraphContractError):
            graph.publish(self.snapshot, previous=replace(self.binding, scope=Scope("other", "scope")))
        with self.assertRaises(GraphContractError):
            graph.publish(replace(self.snapshot, edges=(replace(self.edges[0], origin_revision=2),)))

    def test_publish_receipt_requires_normalized_topology_matching_the_checkpoint(self):
        def answer(_statement, parameters):
            self.assertEqual(parameters["digest"], self.response[0][3])
            self.assertEqual((parameters["node_limit"], parameters["edge_limit"]), (5, 5))
            return self.response

        graph = Neo4jGraphPort(answer, self.authority, node_limit=4, edge_limit=4)
        self.assertEqual(graph.publish(self.snapshot), self.binding)
        self.response[0][5].pop()
        with self.assertRaisesRegex(GraphUnavailable, "retained topology differs"):
            graph.publish(self.snapshot)

    @unittest.skipUnless(os.getenv("WRIT_M8_NEO4J_PASSWORD_FILE"),
                         "requires an isolated authenticated loopback Neo4j instance")
    def test_real_query_api_scope_replay_revocation_and_fencing(self):
        password = Path(os.environ["WRIT_M8_NEO4J_PASSWORD_FILE"]).read_text().strip()
        query = LocalNeo4jQueryApi(int(os.environ["WRIT_M8_NEO4J_PORT"]), "neo4j", password)
        graph = Neo4jGraphPort(query, self.authority, node_limit=4, edge_limit=4)
        graph.initialize_schema()
        self.assertEqual(graph.publish(self.snapshot), self.binding)
        self.assertEqual(self.walk(graph).result.edges, tuple(self.edges[:2]))
        self.assertFalse(self.walk(graph, scope=Scope("isolated", self.scope.project)).available)
        self.assertFalse(self.walk(graph, at=7).available)
        node_id_query = (
            "MATCH (s:WritRecallScope {tenant:$tenant, project:$project})"
            "-[:WRIT_RECALL_CONTAINS]->(n) RETURN elementId(n) ORDER BY elementId(n)"
        )
        params = {"tenant": self.scope.tenant, "project": self.scope.project}
        node_ids = query(node_id_query, params)
        self.assertEqual(len(node_ids), 4)
        self.assertEqual(graph.publish(self.snapshot), self.binding)
        self.assertEqual(query(node_id_query, params), node_ids)

        self.authority.revoke(1, self.memories[1].consent.consent_id, 8)
        self.assertFalse(self.walk(graph).available)
        successor = replace(self.binding, revision=2)
        latest = self.snapshot_at(successor)
        self.assertEqual(graph.publish(latest, previous=self.binding), successor)
        self.assertEqual(self.walk(graph).result, Walk((self.memories[0],), (), False))

        with self.assertRaises(GraphUnavailable):
            graph.publish(self.snapshot, previous=successor)
        with self.assertRaises(GraphUnavailable):
            graph.publish(replace(self.snapshot, observed_at=9), previous=successor)
        self.assertEqual(self.walk(graph).result, Walk((self.memories[0],), (), False))

    @unittest.skipUnless(os.getenv("WRIT_M8_NEO4J_PASSWORD_FILE"),
                         "requires an isolated authenticated loopback Neo4j instance")
    def test_real_query_api_exact_retry_refuses_missing_retained_topology(self):
        password = Path(os.environ["WRIT_M8_NEO4J_PASSWORD_FILE"]).read_text().strip()
        query = LocalNeo4jQueryApi(int(os.environ["WRIT_M8_NEO4J_PORT"]), "neo4j", password)
        graph = Neo4jGraphPort(query, self.authority, node_limit=4, edge_limit=4)
        graph.initialize_schema()
        self.assertEqual(graph.publish(self.snapshot), self.binding)
        self.assertEqual(self.walk(graph).result.edges, tuple(self.edges[:2]))

        removed = query(
            "MATCH (slot:WritRecallScope {tenant:$tenant, project:$project})"
            "-[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode {memory_id:$origin})"
            "-[relation:WRIT_RECALL_EDGE]->(target:WritRecallNode)"
            "<-[:WRIT_RECALL_CONTAINS]-(slot) DELETE relation RETURN count(relation)",
            {"tenant": self.scope.tenant, "project": self.scope.project, "origin": self.names[0]},
        )
        self.assertEqual(removed, [[1]])
        with self.assertRaisesRegex(GraphUnavailable, "retained topology differs"):
            graph.publish(self.snapshot)
        self.assertFalse(self.walk(graph).available)
