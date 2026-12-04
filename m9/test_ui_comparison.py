"""Shared projection, rendering and loopback HTTP acceptance checks."""

from functools import partial
from http.client import HTTPConnection
from http.server import HTTPServer
import json
from threading import Thread
import unittest

from ui_comparison import Handler, MODES, document, projection


class ComparisonTests(unittest.TestCase):
    def test_install_and_rollback(self):
        self.assertEqual(projection("install", "current")[1]["rows"],
                         [["Active", "Prior release"], ["Staged", "Candidate release"]])
        self.assertEqual(projection("install", "conflict")[1]["status"], "reconciliation-required")
        self.assertEqual(projection("install", "rollback")[1]["rows"], [["Active", "Prior release"], ["Staged", "None"]])

    def test_audit_continuation_and_restart_use_shared_snapshot_checks(self):
        for state, sequence in (("current", 1), ("next", 2), ("last", 3)):
            self.assertTrue(projection("audit", state)[1]["rows"][0][0].startswith(f"{sequence} ·"))
        code, view = projection("audit", "changed")
        self.assertEqual(code, 409)
        self.assertEqual(view["next"], ["Restart audit", "restart"])
        self.assertTrue(projection("audit", "restart")[1]["rows"][0][0].startswith("1 ·"))
        self.assertTrue(projection("audit", "restart-last")[1]["rows"][0][0].startswith("4 ·"))

    def test_unavailable_and_stale_are_redacted(self):
        for state, expected in (("current", 200), ("stale", 409), ("unavailable", 503)):
            code, view = projection("restore", state)
            self.assertEqual(code, expected)
            self.assertEqual(bool(view["rows"]), code == 200)
            for mode in MODES:
                markup = document(mode, "restore", view)
                for private in ("private-target", "private-tenant", "private-store", "private-backup", "ledger.sqlite"):
                    self.assertNotIn(private, repr(view))
                    self.assertNotIn(private, markup)
                self.assertIn('<nav aria-label="Control Center">', markup)
                self.assertIn('<a class="skip-link" href="#main-content">Skip to main content</a>'
                              '<nav aria-label="Control Center">', markup)
                self.assertIn('<main id="main-content" tabindex="-1"><h1 tabindex="-1">'
                              'Restore preview</h1>', markup)
                self.assertIn('<p role="status">' + ("" if mode == "client" else view["status"]) + '</p>', markup)
                self.assertEqual(view["status"] in markup, mode != "client")

    def test_loopback_routes_and_assets(self):
        for mode in MODES:
            with self.subTest(mode=mode), HTTPServer(("127.0.0.1", 0), partial(Handler, mode=mode)) as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    with_connection = HTTPConnection(*server.server_address, timeout=3)
                    try:
                        for route, status in (("/api/restore?state=stale", 409),
                                              ("/restore?state=unavailable", 200 if mode == "client" else 503),
                                              (f"/{mode}.js", 200), ("/common.css", 200), ("/missing", 404)):
                            with_connection.request("GET", route)
                            reply = with_connection.getresponse()
                            body = reply.read()
                            self.assertEqual(reply.status, status)
                            self.assertEqual(reply.headers["Cache-Control"], "no-store")
                            if route.startswith("/api"):
                                self.assertEqual(json.loads(body), projection("restore", "stale")[1])
                    finally:
                        with_connection.close()
                finally:
                    server.shutdown()
                    thread.join()
