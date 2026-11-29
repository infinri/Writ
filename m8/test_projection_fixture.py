from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import replace
from threading import Event
from unittest import TestCase

from management_fixture import RecallManagement
from projection_fixture import Projection, ViewBinding, projected_advisory_walk
from recall_fixture import GraphContractError, GraphUnavailable, Walk
from test_recall_fixture import OTHER_PROJECT, SCOPE, edge, memory


class ProjectionStub:
    def read(self, *_args, **_kwargs):
        return self.response


class ProjectionFixtureTest(TestCase):
    def setUp(self):
        self.alpha, self.beta = memory("alpha"), memory("beta")
        self.link = edge("alpha", "beta")
        self.authority = RecallManagement(SCOPE, "store")
        self.authority.reconcile([self.alpha, self.beta], [self.link])
        self.projection = ProjectionStub()
        self.projection.response = Projection(
            ViewBinding(SCOPE, "store", self.authority.revision),
            Walk((self.alpha, self.beta), (self.link,), False),
        )

    def walk(self, authority=None):
        return projected_advisory_walk(
            self.projection, authority or self.authority, SCOPE, "alpha", 5,
            max_depth=2, max_nodes=4, max_edges=4,
        )

    def test_visibility_comes_from_fresh_authority_after_projection_read(self):
        self.assertEqual(self.walk().result, self.projection.response.result)
        projection_read = self.projection.read

        def read_then_revoke(*args, **kwargs):
            result = projection_read(*args, **kwargs)
            self.authority.revoke(self.beta.consent.consent_id, 5)
            return result

        view_before_revocation = self.authority.read_view(SCOPE, 5)
        self.projection.read = read_then_revoke
        outcome = self.walk()
        self.assertFalse(outcome.available)
        self.assertEqual(outcome.result, Walk((), (), False))
        self.assertTrue(view_before_revocation.has_edge(self.link))
        self.assertFalse(self.authority.read_view(SCOPE, 5).has_edge(self.link))

    def test_current_watermark_does_not_substitute_for_consistency(self):
        self.authority.apply_cleanup(self.authority.preview_deletion("beta"))
        self.projection.response = replace(
            self.projection.response, binding=ViewBinding(SCOPE, "store", self.authority.revision),
        )
        with self.assertRaisesRegex(GraphContractError, "memory differs"):
            self.walk()

    def test_projection_edges_require_exact_authoritative_provenance(self):
        self.projection.response = replace(
            self.projection.response,
            result=Walk((self.alpha, self.beta), (edge("alpha", "beta", observed=5),), False),
        )
        with self.assertRaisesRegex(GraphContractError, "edge differs"):
            self.walk()

    def test_empty_and_other_store_are_distinct(self):
        self.projection.response = replace(self.projection.response, result=Walk((), (), False))
        with self.assertRaisesRegex(GraphContractError, "origin differs"):
            self.walk()
        self.authority.apply_cleanup(self.authority.preview_deletion("alpha"))
        self.projection.response = replace(
            self.projection.response, binding=ViewBinding(SCOPE, "store", self.authority.revision),
        )
        self.assertTrue(self.walk().available)
        self.projection.response = replace(
            self.projection.response, binding=ViewBinding(SCOPE, "other", self.authority.revision),
        )
        self.assertFalse(self.walk().available)
        self.projection.response = replace(
            self.projection.response, binding=ViewBinding(OTHER_PROJECT, "store", self.authority.revision),
        )
        with self.assertRaisesRegex(GraphContractError, "requested scope"):
            self.walk()

    def test_authority_outage_withholds_projected_values(self):
        class UnavailableAuthority:
            def read_view(self, *_args):
                raise GraphUnavailable("synthetic outage")

        result = self.walk(UnavailableAuthority())
        self.assertFalse(result.available)
        self.assertEqual(result.result, Walk((), (), False))


    def test_authoritative_snapshot_cannot_split_revocation_and_watermark(self):
        revoked = Event()
        release = Event()
        read_started = Event()
        revoke = self.authority._graph.revoke_consent

        def revoke_then_wait(*args):
            revoke(*args)
            revoked.set()
            if not release.wait(2):
                raise AssertionError("revocation did not resume")

        def read_projection():
            read_started.set()
            return self.walk()

        self.authority._graph.revoke_consent = revoke_then_wait
        with ThreadPoolExecutor(max_workers=2) as workers:
            writer = workers.submit(self.authority.revoke, self.beta.consent.consent_id, 5)
            try:
                self.assertTrue(revoked.wait(2))
                reader = workers.submit(read_projection)
                self.assertTrue(read_started.wait(2))
                with self.assertRaises(TimeoutError):
                    reader.result(timeout=0.05)
            finally:
                release.set()
            writer.result(timeout=2)
            self.assertFalse(reader.result(timeout=2).available)
