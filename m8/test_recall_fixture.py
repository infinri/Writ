from dataclasses import replace
from hashlib import sha256
from unittest import TestCase

from recall_fixture import (
    Consent, Edge, GraphContractError, GraphUnavailable, Memory, Provenance, RecallFixture,
    RetentionReport, Scope, Walk, advisory_walk,
)


SCOPE = Scope("tenant", "project")
OTHER_PROJECT = Scope("tenant", "other")
OTHER_TENANT = Scope("other", "project")


def memory(memory_id, revision=1, *, scope=SCOPE, observed=2, expires=20, retained=17, subject="user"):
    text = f"{memory_id} revision {revision}"
    provenance = Provenance("catalog-fixture", "sha256:" + "a" * 64, observed)
    consent = Consent(scope, f"consent-{memory_id}-{revision}", subject, memory_id, revision,
                      provenance, sha256(text.encode()).hexdigest(), 3, expires)
    return Memory(consent, text, retained)


def edge(origin, target, *, scope=SCOPE, origin_revision=1, target_revision=1, observed=4):
    return Edge(scope, origin, origin_revision, target, target_revision, "contradicts",
                Provenance("catalog-fixture", "sha256:" + "b" * 64, observed))


class RecallFixtureTest(TestCase):
    def setUp(self):
        self.recall = RecallFixture()

    def walk(self, *, scope=SCOPE, depth=2, nodes=9, edges=9, at=5):
        return self.recall.walk(scope, "alpha", at, max_depth=depth, max_nodes=nodes, max_edges=edges)

    def test_exact_scope_is_required_for_lookup_and_edges(self):
        alpha = memory("alpha")
        other = memory("alpha", scope=OTHER_PROJECT)
        self.recall.reconcile([alpha, other, memory("beta", scope=OTHER_TENANT)])
        self.assertEqual(self.recall.get(SCOPE, "alpha", 5), alpha)
        self.assertEqual(self.recall.get(OTHER_PROJECT, "alpha", 5), other)
        self.assertIsNone(self.recall.get(OTHER_TENANT, "alpha", 5))
        with self.assertRaisesRegex(ValueError, "exact tenant and project"):
            self.recall.get(None, "alpha", 5)
        with self.assertRaisesRegex(ValueError, "same scope"):
            self.recall.reconcile(edges=[edge("alpha", "beta")])
        self.assertEqual(self.walk().edges, ())

    def test_catalog_evidence_identity_and_scope_use_canonical_wire_forms(self):
        self.assertEqual(Scope("0_tenant", "project-1").tenant, "0_tenant")
        for tenant in ("UPPER", "tenant.with.dot", "a" * 65, " tenant"):
            with self.subTest(tenant=tenant), self.assertRaisesRegex(ValueError, "tenant or project"):
                Scope(tenant, "project")
        for digest in ("a" * 64, "sha256:" + "A" * 64, "sha256:" + "a" * 63):
            with self.subTest(digest=digest), self.assertRaisesRegex(ValueError, "catalog evidence"):
                Provenance("fixture", digest, 0)

    def test_content_consent_freshness_and_retention(self):
        alpha = memory("alpha", observed=4, expires=12)
        beta = memory("beta", retained=6)
        with self.assertRaisesRegex(ValueError, "content differs"):
            replace(alpha, text="a different document")
        self.recall.reconcile([alpha, beta], [edge("alpha", "beta")])
        self.assertIsNone(self.recall.get(SCOPE, "alpha", 3))
        self.assertEqual(self.walk().memories, (alpha, beta))
        self.assertIsNone(self.recall.get(SCOPE, "alpha", 12))
        self.assertEqual(self.walk(at=6).memories, (alpha,))
        self.recall.revoke_consent(SCOPE, alpha.consent.consent_id, 7)
        self.recall.revoke_consent(SCOPE, alpha.consent.consent_id, 7)
        self.assertIsNone(self.recall.get(SCOPE, "alpha", 7))
        with self.assertRaisesRegex(ValueError, "already recorded"):
            self.recall.revoke_consent(SCOPE, alpha.consent.consent_id, 8)

    def test_revision_import_is_idempotent_and_superseded_data_stays_hidden(self):
        original = memory("alpha")
        current = memory("alpha", 2, observed=6, expires=10)
        beta = memory("beta")
        self.recall.reconcile([beta, current, original], [edge("alpha", "beta")])
        self.recall.reconcile([original, current, beta], [edge("alpha", "beta")])
        self.assertIsNone(self.recall.get(SCOPE, "alpha", 5))
        self.assertEqual(self.recall.get(SCOPE, "alpha", 6), current)
        self.assertIsNone(self.recall.get(SCOPE, "alpha", 10))
        self.assertEqual(self.walk(at=7).edges, ())
        revised = edge("alpha", "beta", origin_revision=2, observed=6)
        self.recall.reconcile(edges=[revised])
        self.assertEqual(self.walk(at=7).edges, (revised,))

    def test_conflicting_or_invalid_import_leaves_prior_state_unchanged(self):
        beta = memory("beta")
        self.recall.reconcile([beta])
        for candidate in (replace(beta, retained_until=18), memory("beta", 3),
                          memory("beta", 2, observed=1), memory("beta", 2, subject="somebody")):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                self.recall.reconcile([memory("alpha"), candidate])
            self.assertIsNone(self.recall.get(SCOPE, "alpha", 5))
            self.assertEqual(self.recall.get(SCOPE, "beta", 5), beta)
        with self.assertRaises(ValueError):
            self.recall.reconcile([memory("alpha")], [edge("alpha", "absent")])
        self.assertIsNone(self.recall.get(SCOPE, "alpha", 5))

    def test_walk_is_deterministic_and_bounded_with_cycles_and_future_links(self):
        alpha, beta, gamma, delta = [memory(name) for name in ("alpha", "beta", "gamma", "delta")]
        links = [edge("beta", "alpha"), edge("alpha", "gamma"), edge("alpha", "beta"),
                 edge("beta", "delta", observed=8)]
        self.recall.reconcile([delta, gamma, beta, alpha], links)
        self.assertEqual(self.walk(depth=0).memories, (alpha,))
        self.assertEqual(self.walk().memories, (alpha, beta, gamma))
        self.assertEqual(self.walk(nodes=2).memories, (alpha, beta))
        self.assertTrue(self.walk(nodes=2).truncated)
        self.assertEqual(self.walk(edges=1).edges, (links[2],))
        self.assertTrue(self.walk(edges=1).truncated)
        self.assertEqual(self.walk(at=8).memories, (alpha, beta, gamma, delta))
        second = RecallFixture()
        second.reconcile([alpha, beta, gamma, delta], list(reversed(links)))
        self.assertEqual(self.walk(), second.walk(SCOPE, "alpha", 5, max_depth=2, max_nodes=9, max_edges=9))

    def test_deleted_lineage_cannot_be_resurrected_or_remain_in_walk(self):
        alpha, beta = memory("alpha"), memory("beta")
        other_beta = memory("beta", scope=OTHER_PROJECT)
        self.recall.reconcile([alpha, beta, other_beta], [edge("alpha", "beta")])
        self.recall.delete(SCOPE, "beta")
        self.recall.delete(SCOPE, "beta")
        self.assertIsNone(self.recall.get(SCOPE, "beta", 5))
        self.assertEqual(self.recall.get(OTHER_PROJECT, "beta", 5), other_beta)
        self.assertEqual(self.walk().memories, (alpha,))
        with self.assertRaisesRegex(ValueError, "deleted"):
            self.recall.reconcile([memory("beta", 2)])
        with self.assertRaisesRegex(ValueError, "exact revisions"):
            self.recall.reconcile(edges=[edge("alpha", "beta")])

    def test_retention_sweep_is_scoped_idempotent_and_preserves_revision_continuity(self):
        alpha = memory("alpha", retained=6)
        beta = memory("beta", retained=6)
        other = memory("alpha", retained=6, scope=OTHER_PROJECT)
        link = edge("alpha", "beta")
        self.recall.reconcile([alpha, beta, other], [link, edge("beta", "alpha")])
        self.assertEqual(self.recall.purge_expired(SCOPE, 5), RetentionReport(0, 0))
        self.assertEqual(self.walk().edges[0], link)
        self.assertEqual(self.recall.purge_expired(SCOPE, 6), RetentionReport(2, 2))
        self.assertEqual(self.recall.purge_expired(SCOPE, 6), RetentionReport(0, 0))
        self.assertEqual(self.walk(), Walk((), (), False))
        self.assertEqual(self.recall.get(OTHER_PROJECT, "alpha", 5), other)
        self.recall.reconcile([alpha, beta])
        self.assertEqual(self.walk(), Walk((), (), False))
        with self.assertRaisesRegex(ValueError, "move backwards"):
            self.recall.purge_expired(SCOPE, 5)
        with self.assertRaisesRegex(ValueError, "conflicting expired"):
            self.recall.reconcile([replace(alpha, retained_until=7)])
        with self.assertRaisesRegex(ValueError, "past its retention deadline"):
            self.recall.reconcile([memory("gamma", retained=6)])
        with self.assertRaisesRegex(ValueError, "exact revisions"):
            self.recall.reconcile(edges=[link])
        current = memory("alpha", 2, observed=7)
        self.recall.reconcile([current, alpha])
        self.assertEqual(self.walk(at=7).memories, (current,))
        self.recall.delete(SCOPE, "beta")
        with self.assertRaisesRegex(ValueError, "deleted"):
            self.recall.reconcile([memory("beta", 2, observed=7)])

    def test_outage_is_distinct_from_an_empty_advisory_walk(self):
        class InterruptedGraph:
            def walk(self, scope, origin, at, *, max_depth, max_nodes, max_edges):
                self.query = (scope, origin, at, max_depth, max_nodes, max_edges)
                raise GraphUnavailable("synthetic outage")

        graph = InterruptedGraph()
        budget = dict(max_depth=2, max_nodes=3, max_edges=4)
        outage = advisory_walk(graph, SCOPE, "alpha", 5, **budget)
        self.assertFalse(outage.available)
        self.assertEqual(outage.result, Walk((), (), False))
        self.assertEqual(graph.query, (SCOPE, "alpha", 5, 2, 3, 4))
        self.assertTrue(advisory_walk(self.recall, SCOPE, "alpha", 5, **budget).available)
        self.recall.reconcile([memory("alpha")])
        self.assertEqual(advisory_walk(self.recall, SCOPE, "alpha", 5, **budget).result, self.walk())
        with self.assertRaisesRegex(ValueError, "exact tenant and project"):
            advisory_walk(self.recall, None, "alpha", 5, **budget)

    def test_graph_port_refuses_unbound_and_overbudget_responses(self):
        class StubGraph:
            def walk(self, *_args, **_kwargs):
                return self.response

        graph = StubGraph()
        alpha, beta, gamma = (memory(name) for name in ("alpha", "beta", "gamma"))
        ab, bc = edge("alpha", "beta"), edge("beta", "gamma")
        budget = dict(max_depth=1, max_nodes=3, max_edges=2)
        graph.response = Walk((alpha, beta), (ab,), False)
        self.assertEqual(advisory_walk(graph, SCOPE, "alpha", 5, **budget).result, graph.response)

        for response in (
            Walk((alpha, memory("beta", scope=OTHER_PROJECT)), (ab,), False),
            Walk((alpha, memory("beta", observed=6)), (ab,), False),
            Walk((alpha, memory("beta", 2)), (ab,), False),
            Walk((alpha, beta, beta), (ab,), False),
            Walk((alpha, beta), (ab, ab), False),
            Walk((alpha, beta), (replace(ab, scope=OTHER_PROJECT),), False),
            Walk((beta, alpha), (ab,), False),
            Walk((alpha, beta), (), False),
            Walk((alpha, beta, gamma), (ab, bc), False),
            Walk((alpha, beta, gamma, memory("delta")), (ab,), False),
            Walk((), (), True),
        ):
            graph.response = response
            with self.subTest(response=response), self.assertRaises(GraphContractError):
                advisory_walk(graph, SCOPE, "alpha", 5, **budget)
