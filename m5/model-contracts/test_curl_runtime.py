"""Exercise the reviewed runtime profile through the curl packaging entry point."""

import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parent
CURL = Path("/usr/bin/curl")
CA = Path("/etc/ssl/certs/ca-certificates.crt")


class RuntimeProfileTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
