import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import browser_management as gateway
import browser_telemetry as telemetry


class BrowserTelemetryTest(unittest.TestCase):
    def test_opt_in_and_protected_directory(self):
        with patch.dict(os.environ, {"WRIT_OTLP_LOCAL": "0"}):
            self.assertIsNone(telemetry.Exporter.configured([]))
        for mode, uid, accepted in (
            (stat.S_IFDIR | 0o755, 0, True), (stat.S_IFDIR | 0o775, 0, False),
            (stat.S_IFDIR | 0o700, 1, False), (stat.S_IFLNK | 0o777, 0, False),
        ):
            self.assertEqual(telemetry._private_directory(SimpleNamespace(st_mode=mode, st_uid=uid)), accepted)

    def test_wire_and_owner_failure_do_not_disclose_request_fields(self):
        with tempfile.TemporaryDirectory() as root, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            path = Path(root) / "otlp.sock"
            listener.bind(str(path))
            listener.listen(1)
            listener.settimeout(3)
            with patch.object(telemetry, "SOCKET", path), patch.object(telemetry, "_private_directory", return_value=True):
                exporter = telemetry.Exporter({("memory", "memory.graph")})
                try:
                    handler = SimpleNamespace(server=SimpleNamespace(telemetry=exporter))
                    scope = {"tenant": "private-tenant", "project": "private-project"}
                    failure = subprocess.TimeoutExpired(["secret-command"], 3)
                    with patch.object(subprocess, "run", side_effect=failure):
                        with self.assertRaises(subprocess.TimeoutExpired):
                            gateway.Management.owner_call(handler, "memory", "memory.graph", scope, ["secret-command"],
                                                          input=b"secret note", env={"token": "secret-token"})
                    exporter.record("memory", "secret-operation", scope, 10, 2, True)
                    for expected, status in (("management.memory.memory.graph", 2), ("management.memory.request", 1)):
                        client, _ = listener.accept()
                        with client, client.makefile("rb") as stream:
                            self.assertEqual(stream.readline(), b"POST /v1/traces HTTP/1.1\r\n")
                            headers = {}
                            while (line := stream.readline()) != b"\r\n":
                                name, value = line.decode().split(":", 1)
                                headers[name] = value.strip()
                            self.assertEqual(headers["Content-Type"], "application/json")
                            payload = stream.read(int(headers["Content-Length"]))
                            self.assertNotIn(b"private", payload)
                            self.assertNotIn(b"secret", payload)
                            span = json.loads(payload)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
                            self.assertEqual((span["name"], span["status"]["code"]), (expected, status))
                            self.assertRegex(span["traceId"], r"^[0-9a-f]{32}$")
                            self.assertRegex(span["spanId"], r"^[0-9a-f]{16}$")
                            self.assertGreaterEqual(int(span["endTimeUnixNano"]), int(span["startTimeUnixNano"]))
                finally:
                    exporter.close()
                    exporter.worker.join(2)

    def test_stalled_or_failed_receiver_never_blocks_the_owner(self):
        entered, release = threading.Event(), threading.Event()
        def stalled(event):
            entered.set()
            release.wait(3)
            raise OSError("unavailable")
        with patch.object(telemetry, "_send", side_effect=stalled):
            exporter = telemetry.Exporter({("knowledge", "knowledge.search")})
            scope = {"tenant": "tenant", "project": "project"}
            try:
                exporter.record("knowledge", "knowledge.search", scope, 0, 1, True)
                self.assertTrue(entered.wait(2))
                for _ in range(100):
                    exporter.record("knowledge", "knowledge.search", scope, 0, 1, True)
                self.assertEqual(exporter.events.qsize(), 32)
                completed = subprocess.CompletedProcess([], 0)
                with patch.object(subprocess, "run", return_value=completed):
                    handler = SimpleNamespace(server=SimpleNamespace(telemetry=exporter))
                    self.assertIs(gateway.Management.owner_call(handler, "knowledge", "knowledge.search", scope, []), completed)
            finally:
                exporter.close()
                release.set()
                exporter.worker.join(2)
            self.assertFalse(exporter.worker.is_alive())
