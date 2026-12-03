import http.client
import io
import json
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


if __name__ == "__main__":
    unittest.main()
