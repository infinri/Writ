"""Shared projection, rendering and loopback HTTP acceptance checks."""

from functools import partial
from http.client import HTTPConnection
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from operations_fixture import CONFIG_CONTRACT
from ui_comparison import Handler, MODES, document, operations_overview, projection


class ComparisonTests(unittest.TestCase):
    def test_overview_keeps_partial_failures_and_omits_unconfigured_checks(self):
        with TemporaryDirectory() as temporary:
            missing = Path(temporary) / "private-config"
            report = operations_overview(missing, None, lambda: {"status": "Backup staged"})
            self.assertEqual(report["status"], "Some configured checks are unavailable")
            self.assertEqual(report["checks"], {"Configuration": "unavailable", "Restore staging": "Backup staged"})
            with self.assertRaisesRegex(ValueError, "configured check"):
                operations_overview(None, None, None)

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
                                              ("/api/configuration", 404), ("/configuration", 404),
                                              (f"/{mode}.js", 200), ("/common.css", 200), ("/management-help.html", 200), ("/missing", 404)):
                            with_connection.request("GET", route)
                            reply = with_connection.getresponse()
                            body = reply.read()
                            self.assertEqual(reply.status, status)
                            self.assertEqual(reply.headers["Cache-Control"], "no-store")
                            if route == "/management-help.html":
                                self.assertIn(b'<section id="UNAVAILABLE">', body)
                                self.assertIn(b"<dt>Recovery</dt>", body)
                            if route.startswith("/api/restore"):
                                self.assertEqual(json.loads(body), projection("restore", "stale")[1])
                    finally:
                        with_connection.close()
                finally:
                    server.shutdown()
                    thread.join()

    def test_hybrid_configuration_checks_only_the_configured_file(self):
        with TemporaryDirectory() as directory:
            config = Path(directory) / "private-config.json"
            supplied = Path(directory) / "different-config.json"
            supplied.write_text(json.dumps({
                "contract": CONFIG_CONTRACT, "store_directory": "private-store",
                "backup_directory": "private-backup", "backup_keep": 7,
            }))
            config.write_bytes(supplied.read_bytes())

            handler = partial(Handler, mode="hybrid", config_path=config)
            with HTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                connection = HTTPConnection(*server.server_address, timeout=3)
                try:
                    def get(route):
                        connection.request("GET", route)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                        return response.read()

                    self.assertIn(b'href="/configuration"', get("/audit"))
                    authority = f"{server.server_address[0]}:{server.server_address[1]}"
                    with patch("ui_comparison.check_config") as read_config:
                        for endpoint in ("/configuration", "/api/configuration"):
                            for target, hosts in (
                                (endpoint, ()),
                                (endpoint, ("other.example",)),
                                (endpoint, ("127.0.0.1",)),
                                (endpoint, ("127.0.0.1:1",)),
                                (endpoint, (f"localhost:{server.server_address[1]}",)),
                                (endpoint, (authority, authority)),
                                (f"http://other.example{endpoint}", (authority,)),
                            ):
                                with self.subTest(target=target, hosts=hosts):
                                    connection.putrequest("GET", target, skip_host=True)
                                    for host in hosts:
                                        connection.putheader("Host", host)
                                    connection.endheaders()
                                    response = connection.getresponse()
                                    self.assertEqual(response.status, 400)
                                    self.assertEqual(response.read(), b"Invalid configuration request authority")
                        read_config.assert_not_called()
                    for diagnostic, html_status in (
                        (None, b"Configuration verified"),
                        ("duplicate-config-field", b"Configuration unavailable"),
                        ("config-unreadable", b"Configuration unavailable"),
                    ):
                        cli = subprocess.run(
                            [sys.executable, "-B", str(Path(__file__).with_name("check_config.py")), str(config)],
                            capture_output=True, check=False, timeout=3,
                        )
                        selector = urlencode({"path": str(supplied)})
                        api = get("/api/configuration?" + selector)
                        html = get("/configuration?state=recheck&" + selector)
                        self.assertEqual(cli.returncode, int(diagnostic is not None))
                        self.assertEqual(api, cli.stdout)
                        self.assertEqual(json.loads(api)["diagnostic"], diagnostic)
                        self.assertIn(b'<p role="status">' + html_status + b'</p>', html)
                        self.assertIn(b'href="/configuration?state=recheck"', html)
                        if diagnostic is not None:
                            self.assertIn(diagnostic.encode(), html)
                        for private in (b"private-store", b"private-backup",
                                        b"private-config.json", b"different-config.json"):
                            self.assertNotIn(private, api)
                            self.assertNotIn(private, html)
                        if diagnostic is None:
                            config.write_bytes(b'{"private-store":1,"private-store":2}')
                        elif diagnostic == "duplicate-config-field":
                            config.unlink()
                finally:
                    connection.close()
                    server.shutdown()
                    thread.join()

    def test_hybrid_server_config_option_cannot_be_used_in_fixture_json_mode(self):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).with_name("ui_comparison.py")),
             "hybrid", "--json", "--config", "private-source.json"],
            capture_output=True, check=False, timeout=3,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"--config cannot be combined with --json; use check_config.py", result.stderr)
        self.assertNotIn(b"private-source.json", result.stderr)
