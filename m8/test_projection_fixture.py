from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import TestCase

from management_fixture import RecallManagement
from projection_fixture import (
    Projection, ReadAdmission, ViewBinding, authorized_projected_walk, projected_advisory_walk,
)
from recall_fixture import GraphContractError, GraphUnavailable, Walk
from test_recall_fixture import OTHER_PROJECT, SCOPE, edge, memory


class ProjectionStub:
    def read(self, *_args, **_kwargs):
        return self.response


class AuthorizationStub:
    def __init__(self):
        self.admission = ReadAdmission("session", SCOPE, 2, 5)
        self.confirmed = True
        self.calls = []

    def admit_read(self, session_id, scope):
        self.calls.append(("admit", session_id, scope))
        return self.admission

    def confirm_read(self, admission):
        self.calls.append(("confirm", admission))
        return self.confirmed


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

    def authorized_walk(self, authorization):
        return authorized_projected_walk(
            authorization, self.projection, self.authority, "session", SCOPE, "alpha",
            max_depth=2, max_nodes=4, max_edges=4,
        )

    def test_allowed_read_uses_admitted_time_for_both_graph_and_authority(self):
        authorization = AuthorizationStub()
        projection_read = self.projection.read
        authority_read = self.authority.read_view

        def read_graph(*args, **budget):
            authorization.calls.append(("projection", args, budget))
            return projection_read(*args, **budget)

        def read_authority(*args):
            authorization.calls.append(("authority", args))
            return authority_read(*args)

        self.projection.read = read_graph
        self.authority.read_view = read_authority
        self.assertEqual(self.authorized_walk(authorization).result, self.projection.response.result)
        self.assertEqual(authorization.calls, [
            ("admit", "session", SCOPE),
            ("projection", (SCOPE, "alpha", 5), {"max_depth": 2, "max_nodes": 4, "max_edges": 4}),
            ("authority", (SCOPE, 5)),
            ("confirm", authorization.admission),
        ])

    def test_denied_or_misbound_admission_never_reads_graph(self):
        authorization = AuthorizationStub()
        original = authorization.admission

        def unexpected_read(*args, **kwargs):
            self.fail("unauthorized request reached a read backend")

        self.projection.read = unexpected_read
        self.authority.read_view = unexpected_read
        for admission in (None, replace(original, scope=OTHER_PROJECT), replace(original, session_id="different")):
            with self.subTest(admission=admission), self.assertRaises(PermissionError):
                authorization.admission = admission
                self.authorized_walk(authorization)
        self.assertEqual(authorization.calls, [("admit", "session", SCOPE)] * 3)

    def test_permission_change_during_graph_read_withholds_the_verified_result(self):
        authorization = AuthorizationStub()
        read = self.projection.read

        def read_then_revoke(*args, **kwargs):
            result = read(*args, **kwargs)
            authorization.confirmed = False
            return result

        self.projection.read = read_then_revoke
        with self.assertRaises(PermissionError):
            self.authorized_walk(authorization)
        self.assertEqual(authorization.calls[-1], ("confirm", authorization.admission))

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

    def test_authoritative_snapshot_requires_exact_read_time(self):
        view = self.authority.read_view(SCOPE, 5)
        for returned_time in (5.0, 6):
            with self.subTest(returned_time=returned_time):
                response = SimpleNamespace(binding=view.binding, at=returned_time, get=view.get, has_edge=view.has_edge)
                self.authority.read_view = lambda *_args: response
                with self.assertRaisesRegex(GraphContractError, "different scope or read time"):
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
            changed = revoke(*args)
            revoked.set()
            if not release.wait(2):
                raise AssertionError("revocation did not resume")
            return changed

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
