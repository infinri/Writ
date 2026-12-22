"""Build and run the host CLI against private synthetic Unix peers."""

import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import unittest


BUILD = Path(sys.argv.pop(1)).resolve()
PROFILE = sys.argv.pop(1) if sys.argv[1:2] == ["release"] else "debug"
DEPS_BUILD = BUILD / PROFILE
SOURCE = Path(__file__).resolve().with_name("command_main.rs")
KEY = "test-result-key"


class HostCommandProcess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        uid = os.geteuid()
        if uid == 0:
            raise RuntimeError("run these peer-identity tests as a non-root user")
        directory = tempfile.TemporaryDirectory(prefix="writ-cli-")
        cls.addClassCleanup(directory.cleanup)
        cls.directory = Path(directory.name)
        cls.endpoint = cls.directory / "host.sock"
        cls.bound = cls.directory / "writ-host"
        subprocess.run(
            [
                SOURCE.with_name("package-command.sh"), BUILD, PROFILE,
                cls.endpoint, str(uid), cls.bound,
            ],
            check=True,
        )
        cls.wrong = cls.compile("wrong", uid ^ (1 << 30))
        cls.unbound = cls.compile("unbound", None)

    @classmethod
    def compile(cls, name, uid):
        binary = cls.directory / name
        env = dict(os.environ)
        for key in ("WRIT_HOST_SOCKET", "WRIT_HOST_SERVICE_UID"):
            env.pop(key, None)
        if uid is not None:
            env.update(
                WRIT_HOST_SOCKET=str(cls.endpoint), WRIT_HOST_SERVICE_UID=str(uid)
            )
        subprocess.run(
            [
                "rustc",
                "--edition=2021",
                "-D", "warnings",
                SOURCE,
                "-L", f"dependency={DEPS_BUILD / 'deps'}",
                "-L", f"native={os.environ['SQLITE3_LIB_DIR']}",
                "--extern", f"writ_host_adapter={BUILD / 'libwrit_host_adapter.rlib'}",
                "--extern", f"writ_kernel={DEPS_BUILD / 'libwrit_kernel.rlib'}",
                "--extern", f"writ_service={DEPS_BUILD / 'libwrit_service.rlib'}",
                "-o", binary,
            ],
            env=env,
            check=True,
        )
        return binary

    def test_packager_refuses_invalid_bindings_without_replacing_existing_output(self):
        original = self.bound.stat()
        for endpoint, uid in (
            ("relative.sock", "1000"),
            ("/" + "x" * 107, "1000"),
            (self.endpoint, "0"),
            (self.endpoint, "4294967295"),
        ):
            with self.subTest(endpoint=endpoint, uid=uid):
                result = subprocess.run(
                    [
                        SOURCE.with_name("package-command.sh"), BUILD, PROFILE,
                        endpoint, uid, self.bound,
                    ],
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(self.bound.stat(), original)

    def test_packager_refuses_to_replace_an_existing_candidate(self):
        original = self.bound.stat()
        dangling = self.directory / "dangling"
        target = self.directory / "absent-target"
        dangling.symlink_to(target)
        self.addCleanup(dangling.unlink)
        for output in (self.bound, dangling):
            with self.subTest(output=output):
                result = subprocess.run(
                    [
                        SOURCE.with_name("package-command.sh"), BUILD, PROFILE,
                        self.endpoint, str(os.geteuid()), output,
                    ],
                    capture_output=True,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.bound.stat(), original)
        self.assertEqual(dangling.readlink(), target)
        self.assertFalse(target.exists())

    def test_packager_leaves_no_output_on_compiler_failure(self):
        missing_build = self.directory / "missing-build"
        output = self.directory / "unpublished"
        result = subprocess.run(
            [
                SOURCE.with_name("package-command.sh"), missing_build, PROFILE,
                self.endpoint, str(os.geteuid()), output,
            ],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.directory.glob(".writ-host.*")), [])

    def setUp(self):
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(self.listener.close)
        self.addCleanup(self.endpoint.unlink)
        self.listener.bind(str(self.endpoint))
        self.listener.listen(1)
        self.listener.settimeout(3)

    def spawn(self, binary, args, output=subprocess.PIPE, **options):
        process = subprocess.Popen(
            [binary, *args], stdout=output, stderr=subprocess.PIPE, **options
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def receive(self, client):
        client.settimeout(3)
        with client.makefile("rb") as request:
            length, kind = struct.unpack("!IB", request.read(5))
            self.assertEqual(kind, 1)
            return json.loads(request.read(length))

    def send(self, client, reply):
        payload = json.dumps(reply).encode()
        client.sendall(struct.pack("!IB", len(payload), 1) + payload)

    def receipt_args(self):
        return ["receipt-status", "--idempotency-key", KEY]

    def create_args(self):
        digest = f"sha256:{'a' * 64}"
        return [
            "create-file",
            "--target", "out/result",
            "--source", "in/source",
            "--snapshot", f"snap-{'b' * 64}",
            "--manifest", digest,
            "--content", digest,
            "--idempotency-key", KEY,
        ]

    def test_receipt_command_exchanges_one_request(self):
        process = self.spawn(self.bound, self.receipt_args())
        with self.listener.accept()[0] as client:
            self.assertEqual(
                self.receive(client), {"op": "status.receipt", "idempotency_key": KEY}
            )
            self.send(client, {"ok": True, "status": "unknown_reconcile"})
            self.assertEqual(client.recv(1), b"")
        output, diagnostic = process.communicate(timeout=3)
        self.assertEqual((process.returncode, diagnostic), (0, b""))
        self.assertEqual(
            json.loads(output),
            {
                "contract": "writ-host-command-result/1",
                "outcome": "receipt_status",
                "status": "unknown_reconcile",
            },
        )

    def test_wrong_peer_receives_no_application_bytes(self):
        process = self.spawn(self.wrong, self.receipt_args())
        with self.listener.accept()[0] as client:
            client.settimeout(3)
            self.assertEqual(client.recv(1), b"")
        output, diagnostic = process.communicate(timeout=3)
        self.assertEqual((process.returncode, diagnostic), (1, b""))
        self.assertEqual(json.loads(output)["reason"], "peer_identity")

    def test_unbound_and_invalid_commands_never_connect(self):
        result = subprocess.run(
            [self.unbound, *self.receipt_args()],
            env=dict(os.environ, WRIT_HOST_SOCKET=str(self.endpoint),
                     WRIT_HOST_SERVICE_UID=str(os.geteuid())),
            capture_output=True,
            timeout=3,
            check=False,
        )
        self.assertEqual((result.returncode, result.stdout), (1, b""))
        process = self.spawn(self.bound, ["receipt-status", "--idempotency-key"])
        output, _ = process.communicate(timeout=3)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(json.loads(output)["outcome"], "invalid_command")
        self.listener.setblocking(False)
        with self.assertRaises(BlockingIOError):
            self.listener.accept()

    def test_full_listener_backlog_has_a_connection_deadline(self):
        for _ in range(16):
            queued = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(queued.close)
            queued.setblocking(False)
            try:
                queued.connect(str(self.endpoint))
            except BlockingIOError:
                break
        else:
            self.fail("synthetic listener queue did not fill")

        process = self.spawn(self.bound, self.receipt_args())
        output, diagnostic = process.communicate(timeout=4)
        self.assertEqual((process.returncode, diagnostic), (1, b""))
        self.assertEqual(json.loads(output)["outcome"], "endpoint_unavailable")

    def test_lost_create_reply_keeps_original_key(self):
        process = self.spawn(self.bound, self.create_args())
        with self.listener.accept()[0] as client:
            request = self.receive(client)
            self.assertEqual(request["op"], "effect.request")
            self.assertEqual(request["idempotency_key"], KEY)
        output, diagnostic = process.communicate(timeout=3)
        self.assertEqual((process.returncode, diagnostic), (3, b""))
        report = json.loads(output)
        self.assertEqual(report["outcome"], "submission_uncertain")
        self.assertEqual(report["idempotency_key"], KEY)

    def test_lost_reply_can_be_reconciled_after_listener_restart(self):
        create = self.spawn(self.bound, self.create_args())
        with self.listener.accept()[0] as original:
            self.assertEqual(self.receive(original)["idempotency_key"], KEY)
        output, diagnostic = create.communicate(timeout=3)
        self.assertEqual((create.returncode, diagnostic), (3, b""))
        original_key = json.loads(output)["idempotency_key"]

        self.listener.setblocking(False)
        with self.assertRaises(BlockingIOError):
            self.listener.accept()
        self.listener.close()
        self.endpoint.unlink()

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as restarted:
            restarted.bind(str(self.endpoint))
            restarted.listen()
            restarted.settimeout(3)
            with tempfile.TemporaryDirectory(dir=self.directory) as alternate:
                decoy_path = str(Path(alternate) / "override.sock")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as decoy:
                    decoy.bind(decoy_path)
                    decoy.listen()
                    readback = self.spawn(
                        self.bound,
                        ["receipt-status", "--idempotency-key", original_key],
                        cwd=alternate,
                        env=dict(
                            os.environ,
                            WRIT_HOST_SOCKET=decoy_path,
                            WRIT_HOST_SERVICE_UID="0",
                        ),
                    )
                    with restarted.accept()[0] as client:
                        self.assertEqual(
                            self.receive(client),
                            {"op": "status.receipt", "idempotency_key": KEY},
                        )
                        self.send(client, {"ok": True, "status": "observed_success"})
                    decoy.setblocking(False)
                    with self.assertRaises(BlockingIOError):
                        decoy.accept()

        output, diagnostic = readback.communicate(timeout=3)
        self.assertEqual((readback.returncode, diagnostic), (0, b""))
        self.assertEqual(
            json.loads(output),
            {
                "contract": "writ-host-command-result/1",
                "outcome": "receipt_status",
                "status": "observed_success",
            },
        )

    def test_lost_stdout_after_receipt_requires_readback(self):
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end, "wb") as output:
            process = self.spawn(self.bound, self.create_args(), output)
        with self.listener.accept()[0] as client:
            self.assertEqual(self.receive(client)["idempotency_key"], KEY)
            self.send(client, {"ok": True, "receipt_id": "receipt-one"})
        _, diagnostic = process.communicate(timeout=3)
        self.assertEqual(process.returncode, 3)
        self.assertIn(b"read back the original idempotency key", diagnostic)


if __name__ == "__main__":
    unittest.main()
