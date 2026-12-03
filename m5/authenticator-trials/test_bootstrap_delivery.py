import http.client
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import unittest

from bootstrap_delivery import DeliveryServer, HEADERS, MAX_RECORD_BYTES, read_bundle


class DeliveryTests(unittest.TestCase):
    def test_bundle_supplies_exact_origin_shape_and_headers(self):
        bundle = {
            "contract": "writ-bootstrap-browser/1",
            "origin": "http://localhost:8844",
            "page": "page",
            "script": "script",
            "headers": HEADERS,
        }

        def record(obj):
            return (json.dumps(obj) + "\n").encode("utf-8")

        self.assertEqual(
            read_bundle(io.BytesIO(record(bundle))),
            ("http://localhost:8844", 8844, b"page", b"script"),
        )
        for origin in (
            "http://localhost:0",
            "http://localhost:80",
            "http://localhost:65536",
            "http://localhost:0443",
            "http://localhost:8844/",
            "http://127.0.0.1:8844",
            "https://localhost:8844",
            "http://localhost.evil:8844",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                read_bundle(io.BytesIO(record(dict(bundle, origin=origin))))
        for invalid in (
            b"",
            record(bundle)[:-1],
            b" " * MAX_RECORD_BYTES + b"\n",
            b'{"contract":"a","contract":"b"}\n',
            record(dict(bundle, headers={})),
            record(dict(bundle, additional="member")),
        ):
            with self.subTest(invalid=invalid[:100]), self.assertRaises(ValueError):
                read_bundle(io.BytesIO(invalid))

    def test_process_recognizes_held_approval_port_without_disclosing_assets(self):
        entry = Path(__file__).with_name("bootstrap_delivery.py")
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            port = holder.getsockname()[1]
            bundle = {
                "contract": "writ-bootstrap-browser/1",
                "origin": f"http://localhost:{port}",
                "page": "private page",
                "script": "private script",
                "headers": HEADERS,
            }
            process = subprocess.run(
                [sys.executable, "-B", str(entry)],
                input=(json.dumps(bundle) + "\n").encode(),
                capture_output=True,
                timeout=5,
            )
        self.assertEqual(process.returncode, 1)
        self.assertEqual(process.stdout, b"")
        self.assertEqual(process.stderr, b"bootstrap delivery approval port is already held\n")

    def test_private_asset_paths_and_exact_http_binding(self):
        bundle = ("http://localhost:8844", 0, b"synthetic page", b"synthetic script")
        with DeliveryServer(bundle) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                script = server.path + "bootstrap.js"
                site = {"Sec-Fetch-Site": "none"}
                same = {"Sec-Fetch-Site": "same-origin"}
                for method, path, extra, status, content in (
                    ("GET", server.path, site, 200, b"synthetic page"),
                    ("GET", script, same, 200, b"synthetic script"),
                    ("GET", "/", site, 404, b"Not found\n"),
                    ("GET", "/bootstrap.js", same, 404, b"Not found\n"),
                    ("GET", server.path, {}, 404, b"Not found\n"),
                    ("GET", server.path, same, 404, b"Not found\n"),
                    ("GET", script, site, 404, b"Not found\n"),
                    ("GET", server.path, dict(site, Origin="http://localhost:7777"), 404, b"Not found\n"),
                    ("GET", server.path, dict(site, Host="127.0.0.1:8844"), 404, b"Not found\n"),
                    ("GET", server.path + "?data=x", site, 404, b"Not found\n"),
                    ("GET", server.path, dict(site, **{"Content-Length": "1"}), 404, b"Not found\n"),
                    ("POST", server.path, site, 404, b"Not found\n"),
                ):
                    with self.subTest(method=method, path=path, extra=extra):
                        conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                        try:
                            conn.request(method, path, headers={"Host": server.host, **extra})
                            response = conn.getresponse()
                            self.assertEqual(response.status, status)
                            self.assertEqual(response.read(), content)
                            for name, value in HEADERS.items():
                                self.assertEqual(response.getheader(name), value)
                            self.assertIsNone(response.getheader("Set-Cookie"))
                        finally:
                            conn.close()
            finally:
                server.shutdown()
                thread.join()

    def test_next_ceremony_can_bind_immediately_after_delivery(self):
        with DeliveryServer(("http://localhost", 0, b"page", b"script")) as server:
            port = server.server_port
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                try:
                    conn.request(
                        "GET",
                        server.path,
                        headers={"Host": server.host, "Sec-Fetch-Site": "none"},
                    )
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b"page")
                finally:
                    conn.close()
            finally:
                server.shutdown()
                thread.join()
        with DeliveryServer((f"http://localhost:{port}", port, b"next", b"script")) as next_server:
            self.assertEqual(next_server.server_port, port)
            self.assertNotEqual(next_server.path, server.path)


if __name__ == "__main__":
    unittest.main()
