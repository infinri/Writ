import http.client
import signal
import subprocess
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop_bootstrap import BootstrapServer, HOST, ORIGIN, read_line, serve_ceremony


class DesktopBootstrapTest(unittest.TestCase):
    def test_only_the_owner_code_and_exact_origin_can_use_the_one_shot_ceremony(self):
        expected = b'{"credential":"synthetic-only"}\n'
        helper_source = (
            "import sys\n"
            f"if sys.stdin.buffer.readline() != {expected!r}: raise SystemExit(1)\n"
            "print('enrolled', flush=True)\n"
        )
        with (BootstrapServer(("127.0.0.1", 0), "designated-canary") as server,
              subprocess.Popen(["/usr/bin/python3", "-c", helper_source],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE) as helper):
            server.options = b'{"publicKey":{"challenge":"synthetic-options"}}'
            server.helper = helper
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            worker.start()
            try:
                defaults = {"Host": HOST, "Origin": ORIGIN, "Sec-Fetch-Site": "same-origin",
                            "X-Writ-Desktop-Bootstrap": "designated-canary", "Content-Type": "application/json"}

                def request(path, body, **overrides):
                    headers = defaults | overrides
                    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
                    try:
                        connection.request("POST", path, body, headers)
                        with connection.getresponse() as response:
                            return response.status, response.read()
                    finally:
                        connection.close()

                self.assertEqual(request("/finish", expected), (403, b""))
                for name, value in (("Host", "other.example"), ("Origin", "http://localhost:38174"),
                                    ("Sec-Fetch-Site", "same-site"), ("X-Writ-Desktop-Bootstrap", "wrong-code")):
                    self.assertEqual(request("/begin", b"{}", **{name: value}), (403, b""))
                self.assertEqual(request("/begin", b"{}"), (200, server.options))
                self.assertEqual(request("/begin", b"{}"), (403, b""))
                self.assertEqual(request("/finish", expected), (200, b""))
                self.assertEqual(request("/finish", expected), (403, b""))
                self.assertEqual(server.phase, "enrolled")
            finally:
                server.shutdown()
                worker.join(timeout=5)
                if helper.poll() is None:
                    helper.kill()

    def test_helper_output_rejects_truncated_or_multiple_records(self):
        for output in (b"enrolled", b"enrolled\nsecond\n"):
            with (self.subTest(output=output),
                  subprocess.Popen(["/usr/bin/python3", "-c", f"print({output!r}.decode(), end='')"],
                                   stdout=subprocess.PIPE) as helper):
                with self.assertRaisesRegex(ValueError, "malformed"):
                    read_line(helper.stdout, 3)

    def test_ceremony_deadline_interrupts_a_blocking_operation_and_clears_the_alarm(self):
        observer = SimpleNamespace(phase="finish", handle_request=lambda: time.sleep(3))
        original = signal.getsignal(signal.SIGALRM)
        with patch("desktop_bootstrap.CEREMONY_SECONDS", 0.05), patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "expired"):
                serve_ceremony(observer, "synthetic")
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))
        self.assertIs(signal.getsignal(signal.SIGALRM), original)
