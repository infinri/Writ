"""Conventional tests for the Neo4j projection and independent authority boundary."""

from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from benchmark_graph import workload
from durable_recall import SQLiteRecall
from neo4j_graph import (
    LocalNeo4jQueryApi, Neo4jBoundedGraphPort, Neo4jGraphPort, _edge_row, _snapshot_digest, _snapshot_rows,
)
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

    def test_bounded_walk_requires_exact_ordered_prefix_and_checkpoint(self):
        checkpoint = self.response[0][3]
        header = [[self.scope.tenant, self.scope.project, self.binding.store_id, 1, 8, checkpoint, 1]]

        for refusal in ([], [[[]]], [[[_edge_row(self.edges[1])]]]):
            def incomplete(_statement, parameters):
                if "limit" not in parameters:
                    return header
                self.assertEqual(parameters["digest"], checkpoint)
                self.assertEqual(parameters["revision"], self.binding.revision)
                self.assertEqual(parameters["origin"], self.names[0])
                return refusal

            graph = Neo4jBoundedGraphPort(incomplete, self.authority)
            self.assertFalse(self.walk(graph).available)

        probes = []

        def budgeted(_statement, parameters):
            if "limit" not in parameters:
                return header
            probes.append((parameters["origin"], parameters["limit"]))
            edge = self.edges[self.names.index(parameters["origin"])]
            return [[[_edge_row(edge)]]]

        graph = Neo4jBoundedGraphPort(budgeted, self.authority)
        result = projected_advisory_walk(
            graph, self.authority, self.scope, self.names[0], 8,
            max_depth=3, max_nodes=4, max_edges=1,
        )
        self.assertEqual(probes, [(self.names[0], 2), (self.names[1], 1)])
        self.assertEqual(result.result, Walk(tuple(self.memories[:2]), (self.edges[0],), True))

    @unittest.skipUnless(os.getenv("WRIT_M8_NEO4J_PASSWORD_FILE"),
                         "requires an isolated authenticated loopback Neo4j instance")
    def test_retained_edges_require_stored_and_physical_endpoints_to_agree(self):
        password = Path(os.environ["WRIT_M8_NEO4J_PASSWORD_FILE"]).read_text().strip()
        query = LocalNeo4jQueryApi(int(os.environ["WRIT_M8_NEO4J_PORT"]), "neo4j", password)
        graph = Neo4jGraphPort(query, self.authority, node_limit=4, edge_limit=4)
        graph.initialize_schema()
        self.assertEqual(graph.publish(self.snapshot), self.binding)
        bounded = Neo4jBoundedGraphPort(query, self.authority, node_limit=4, edge_limit=4)
        rust_source = Path(__file__).parent / "neo4j" / "src"
        retained = (rust_source / "read.cypher").read_text() + (rust_source / "retained.cypher").read_text()
        params = {"tenant": self.scope.tenant, "project": self.scope.project,
                  "origin": self.names[0], "at": 8, "node_limit": 5, "edge_limit": 5}
        def compact_edges():
            rows = query(retained, params)
            self.assertEqual(len(rows), 1)
            return rows[0][-1]

        authority_checkpoint = self.authority.restore_checkpoint()
        expected_digest = self.response[0][3]
        graph.verify_restore_candidate(authority_checkpoint, 8, expected_digest)
        with self.assertRaisesRegex(GraphUnavailable, "authority differs"):
            graph.verify_restore_candidate(authority_checkpoint, 9, expected_digest)
        with self.assertRaisesRegex(GraphUnavailable, "current checkpoint"):
            graph.verify_restore_candidate(replace(authority_checkpoint, operations_sha256="0" * 64), 8, expected_digest)
        self.assertTrue(all(len(edge) == 8 for edge in compact_edges()))
        for property_name in ("origin", "target"):
            for value in (None, "different"):
                with self.subTest(property_name=property_name, value=value):
                    assignments = {"origin": self.names[0], "target": self.names[1], property_name: value}
                    rows = query(
                        "MATCH (slot:WritRecallScope {tenant:$tenant, project:$project})"
                        "-[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode {memory_id:$origin})"
                        "-[r:WRIT_RECALL_EDGE]->(:WritRecallNode)<-[:WRIT_RECALL_CONTAINS]-(slot)"
                        " SET r += $assignments RETURN count(r)", {**params, "assignments": assignments},
                    )
                    self.assertEqual(rows, [[1]])
                    self.assertEqual(compact_edges().count([]), 1)
                    with self.assertRaises(GraphContractError):
                        graph.verify_restore_candidate(authority_checkpoint, 8, expected_digest)
                    with self.assertRaises(GraphContractError):
                        graph.publish(self.snapshot)
                    for reader in (graph, bounded):
                        with self.assertRaises(GraphContractError):
                            self.walk(reader)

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
        bounded = Neo4jBoundedGraphPort(query, self.authority, node_limit=4, edge_limit=4)
        self.assertFalse(self.walk(bounded).available)
        successor = replace(self.binding, revision=2)
        latest = self.snapshot_at(successor)
        self.assertEqual(graph.publish(latest, previous=self.binding), successor)
        expected = Walk((self.memories[0],), (), False)
        self.assertEqual(self.walk(graph).result, expected)
        self.assertEqual(self.walk(bounded).result, expected)

        with self.assertRaises(GraphUnavailable):
            graph.publish(self.snapshot, previous=successor)
        with self.assertRaises(GraphUnavailable):
            graph.publish(replace(self.snapshot, observed_at=9), previous=successor)
        self.assertEqual(self.walk(graph).result, expected)

    @unittest.skipUnless(os.getenv("WRIT_M8_NEO4J_PASSWORD_FILE"),
                         "requires an isolated authenticated loopback Neo4j instance")
    def test_real_bounded_adjacencies_match_full_projection_on_branch_and_cycle(self):
        password = Path(os.environ["WRIT_M8_NEO4J_PASSWORD_FILE"]).read_text().strip()
        query = LocalNeo4jQueryApi(int(os.environ["WRIT_M8_NEO4J_PORT"]), "neo4j", password)
        full = Neo4jGraphPort(query, self.authority, node_limit=4, edge_limit=8)
        bounded = Neo4jBoundedGraphPort(query, self.authority, node_limit=4, edge_limit=8)
        full.initialize_schema()
        early = replace(self.edges[0], target=self.names[2])
        late = replace(self.edges[0], target=self.names[3], evidence=replace(self.edges[0].evidence, observed_at=9))
        back = replace(self.edges[0], origin=self.names[2], target=self.names[0])
        self.authority.reconcile(1, edges=[late, early, back])
        successor = replace(self.binding, revision=2)
        snapshot = self.authority.projection_snapshot(successor, 8, max_nodes=4, max_edges=8)
        self.assertEqual(full.publish(snapshot), successor)

        for at in (8, 9):
            for depth, nodes, edges in ((0, 1, 0), (2, 2, 1), (4, 4, 8), (1, 4, 0)):
                def read(port):
                    return projected_advisory_walk(
                        port, self.authority, self.scope, self.names[0], at,
                        max_depth=depth, max_nodes=nodes, max_edges=edges,
                    )
                with self.subTest(at=at, depth=depth, nodes=nodes, edges=edges):
                    observed = read(bounded)
                    self.assertTrue(observed.available)
                    self.assertEqual(observed, read(full))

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
        bounded = Neo4jBoundedGraphPort(query, self.authority, node_limit=4, edge_limit=4)
        self.assertFalse(self.walk(bounded).available)
