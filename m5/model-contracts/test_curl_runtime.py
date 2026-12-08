"""Exercise the reviewed runtime profile through the curl packaging entry point."""

from contextlib import contextmanager, ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import runpy
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parent
CURL = Path("/usr/bin/curl")
CA = Path("/etc/ssl/certs/ca-certificates.crt")


@contextmanager
def installed_peer(root, generation, *, verified=True):
    directory = root / generation
    directory.mkdir()
    cert, key = directory / "tls.pem", directory / "tls.key"
    subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", cert], check=True, capture_output=True)
    curl_digest = hashlib.sha256(CURL.read_bytes()).hexdigest()
    ca_digest = hashlib.sha256(cert.read_bytes()).hexdigest()
    packager = HERE / "package-curl.sh"
    candidate, installed = directory / "candidate", directory / "installed"
    subprocess.run([packager, CURL, curl_digest, candidate, cert, ca_digest], check=True)
    if verified:
        raw = subprocess.check_output([sys.executable, "-B", HERE / "curl-runtime.py", "--bundle", candidate,
                                       "observe", "--curl-sha256", curl_digest, "--ca-sha256", ca_digest])
        profile = directory / "profile.json"
        profile.write_bytes(raw)
        subprocess.run([packager, "--runtime-profile", profile, hashlib.sha256(raw).hexdigest(),
                        CURL, curl_digest, installed, cert, ca_digest], check=True)
    else:
        installed = candidate

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = generation.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield installed, f"https://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()


class RuntimeProfileTests(unittest.TestCase):
    def test_loader_accepts_only_the_same_process_named_or_unnamed_vdso(self):
        trace = runpy.run_path(str(HERE / "curl-runtime.py"))["trace_verified_closure"]
        interpreter = "/lib64/ld-linux-x86-64.so.2"
        libraries = {"interpreter": {"path": str(Path(interpreter).resolve())}}
        evidence = {"vdso": 0x1234, "binary_base": 0x4242,
                    "bases": {libraries["interpreter"]["path"]: {0x5678}},
                    "mapped": {str(CURL.resolve()), libraries["interpreter"]["path"]}}
        file_row = f"\t{interpreter} (0x5678)\n"
        for row in ("\t (0x00001234)\n", "\tlinux-vdso.so.1 (0x1234)\n",
                    "\t (0x4242)\n\tlinux-vdso.so.1 (0x1234)\n"):
            with patch.dict(trace.__globals__, loader_snapshot=Mock(return_value=(row + file_row, evidence))):
                trace(CURL, libraries)
        for rows in (file_row, "\t (0x4444)\n" + file_row,
                     "\t (0x1234)\n\t (0x2468)\n" + file_row,
                     "\t (0x1234)\n\t (0x4242)\n\t (0x4242)\n" + file_row,
                     "\t (0x1234)\n\tlibother => not found\n" + file_row):
            with patch.dict(trace.__globals__, loader_snapshot=Mock(return_value=(rows, evidence))), self.assertRaises(ValueError):
                trace(CURL, libraries)
        unexpected = evidence | {"mapped": evidence["mapped"] | {"/tmp/other.so"}}
        with patch.dict(trace.__globals__, loader_snapshot=Mock(return_value=("\t (0x1234)\n" + file_row, unexpected))), self.assertRaises(ValueError):
            trace(CURL, libraries)

    def test_rotated_profile_requires_its_own_trust_and_previous_bundle_reopens(self):
        with TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            old, old_url = stack.enter_context(installed_peer(root, "old"))
            new, new_url = stack.enter_context(installed_peer(root, "new"))
            for bundle, url, expected in [(old, old_url, b"old"), (new, old_url, None),
                                          (new, new_url, b"new"), (old, new_url, None),
                                          (old, old_url, b"old")]:
                result = subprocess.run([bundle / "curl-verified", "--disable", "--silent", "--show-error",
                                         "--proxy", "", "--cacert", bundle / "ca.pem",
                                         "--capath", bundle / "empty-ca-directory", url],
                                        capture_output=True, env={}, timeout=15)
                if expected is None:
                    self.assertEqual(result.returncode, 60)
                    self.assertEqual(result.stdout, b"")
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, expected)

    def test_verified_closure_is_published_and_changed_inputs_are_refused(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "original"
            target = root / "verified"
            args = [str(CURL), hashlib.sha256(CURL.read_bytes()).hexdigest()]
            ca = [str(CA), hashlib.sha256(CA.read_bytes()).hexdigest()]
            package = [str(HERE / "package-curl.sh")]
            reader = [sys.executable, "-B", str(HERE / "curl-runtime.py"), "--bundle"]
            subprocess.run([*package, *args, str(original), *ca], check=True)
            observe = [*reader, str(original), "observe", "--curl-sha256", args[1], "--ca-sha256", ca[1]]
            raw = subprocess.check_output(observe)
            self.assertEqual(raw, subprocess.check_output(observe))
            reviewed = root / "reviewed.json"
            reviewed.write_bytes(raw)
            checksum = hashlib.sha256(raw).hexdigest()
            subprocess.run(
                [*package, "--runtime-profile", str(reviewed), checksum, *args, str(target), *ca], check=True,
            )
            verify = [*reader, str(target), "verify", str(reviewed), "--profile-sha256", checksum]
            subprocess.run(verify, check=True)
            self.assertEqual((target / "runtime-profile.json").read_bytes(), raw)

            launcher = target / "curl-verified"
            launched = subprocess.check_output([launcher, "--disable", "--version"], env={})
            self.assertEqual(launched, subprocess.check_output([CURL, "--disable", "--version"], env={}))

            # Observe and failed readbacks must never reach the loader trace.
            functions = runpy.run_path(str(HERE / "curl-runtime.py"))
            inspect = functions["inspect"]
            verify_profile = functions["verify"]
            trace = Mock(side_effect=AssertionError("unverified load-time inputs reached the loader"))
            with patch.dict(verify_profile.__globals__, trace_verified_closure=trace):
                self.assertEqual(inspect(target, args[1], ca[1]), json.loads(raw))
                with self.assertRaisesRegex(ValueError, "profile differs from the reviewed SHA-256"):
                    verify_profile(target, reviewed, "0" * 64)
                substituted = json.loads(raw)
                substituted["libraries"]["interpreter"]["sha256"] = "0" * 64
                changed = (json.dumps(substituted, indent=2, sort_keys=True) + "\n").encode()
                reviewed.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, "differs from the reviewed runtime profile"):
                    verify_profile(target, reviewed, hashlib.sha256(changed).hexdigest())
                trace.assert_not_called()

            profile = json.loads(raw)
            self.assertIn("interpreter", profile["libraries"])
            self.assertIn("libcurl.so.4", profile["libraries"])
            for changed in (
                profile | {"curl_sha256": "0" * 64},
                profile | {"ca_sha256": "0" * 64},
                profile | {"libraries": {}},
                profile | {"libraries": profile["libraries"] | {"libcurl.so.4": {
                    **profile["libraries"]["libcurl.so.4"], "sha256": "0" * 64,
                }}},
            ):
                rejected = root / "rejected"
                edited = (json.dumps(changed, indent=2, sort_keys=True) + "\n").encode()
                reviewed.write_bytes(edited)
                result = subprocess.run(
                    [*package, "--runtime-profile", str(reviewed), hashlib.sha256(edited).hexdigest(),
                     *args, str(rejected), *ca],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("curl runtime verification failed", result.stderr)
                self.assertFalse(rejected.exists())
                self.assertFalse(list(root.glob(".writ-curl.*")))

            reviewed.write_bytes(raw)
            result = subprocess.run(
                [*package, "--runtime-profile", str(reviewed), "0" * 64, *args, str(rejected), *ca],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("staged files did not match the reviewed SHA-256", result.stderr)
            self.assertFalse(rejected.exists())
            directory = target / "empty-ca-directory"
            directory.chmod(0o755)
            (directory / "unreviewed.pem").write_bytes(b"unreviewed")
            result = subprocess.run(
                verify, capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("expected the packaged empty CA directory", result.stderr)
            refused = subprocess.run([launcher, "--version"], capture_output=True)
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(refused.stdout, b"")
            self.assertIn(b"expected the packaged empty CA directory", refused.stderr)


if __name__ == "__main__":
    unittest.main()
