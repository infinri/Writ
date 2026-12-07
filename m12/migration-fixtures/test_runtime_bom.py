"""Check deterministic CycloneDX output for the reviewed curl closure contract."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from release_evidence import sha256
from runtime_bom import PROFILE_CONTRACT, runtime_bom


CREATED = "2026-12-07T12:00:00Z"
SOURCE = "0" * 40
LOADER = "/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
LIBCURL = "/usr/lib/x86_64-linux-gnu/libcurl.so.4.8.0"


def profile_bytes(profile):
    return (json.dumps(profile, indent=2, sort_keys=True) + "\n").encode("ascii")


class RuntimeBomTest(unittest.TestCase):
    def setUp(self):
        self.profile = {
            "contract": PROFILE_CONTRACT,
            "curl_sha256": "a" * 64,
            "ca_sha256": "b" * 64,
            "libraries": {
                "interpreter": {"path": LOADER, "sha256": "c" * 64},
                "libcurl.so.4": {"path": LIBCURL, "sha256": "d" * 64},
            },
        }

    def test_exact_files_and_aliases_are_deterministic(self):
        self.profile["libraries"]["ld-linux-x86-64.so.2"] = self.profile["libraries"]["interpreter"]
        raw = profile_bytes(self.profile)
        arguments = dict(expected_profile_sha256=sha256(raw), source_commit=SOURCE, created=CREATED)
        output = runtime_bom(raw, **arguments)
        self.assertEqual(runtime_bom(raw, **arguments), output)
        document = json.loads(output)
        self.assertEqual((document["bomFormat"], document["specVersion"]), ("CycloneDX", "1.6"))
        root = document["metadata"]["component"]
        files = {item["name"]: item for item in [root, *document["components"]]}
        self.assertEqual(set(files), {"./curl", "./ca.pem", "." + LOADER, "." + LIBCURL})
        self.assertIn("Distribution loader", files["." + LOADER]["description"])
        for filename, digest in (("./curl", "a"), ("./ca.pem", "b"), ("." + LOADER, "c"), ("." + LIBCURL, "d")):
            self.assertEqual(files[filename]["hashes"], [{"alg": "SHA-256", "content": digest * 64}])

    def test_refuses_wrong_digest_and_conflicting_or_noncanonical_input(self):
        raw = profile_bytes(self.profile)
        with self.assertRaisesRegex(ValueError, "reviewed SHA-256"):
            runtime_bom(raw, expected_profile_sha256="0" * 64, source_commit=SOURCE, created=CREATED)
        for changed, diagnostic in (
            (raw + b"\n", "canonical"),
            (profile_bytes(self.profile | {"libraries": self.profile["libraries"] | {
                "alias": {"path": LOADER, "sha256": "e" * 64},
            }}), "conflicting digests"),
            (profile_bytes(self.profile | {"libraries": self.profile["libraries"] | {
                "alias": {"path": "/usr/lib/x86_64-linux-gnu/../lib.so", "sha256": "e" * 64},
            }}), "distribution runtime path"),
        ):
            with self.subTest(diagnostic=diagnostic), self.assertRaisesRegex(ValueError, diagnostic):
                runtime_bom(changed, expected_profile_sha256=sha256(changed), source_commit=SOURCE, created=CREATED)

    def test_cli_verifies_exact_reproduction(self):
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "profile.json"
            output = Path(directory) / "runtime.cdx.json"
            raw = profile_bytes(self.profile)
            profile.write_bytes(raw)
            argv = [sys.executable, "-B", str(Path(__file__).with_name("runtime_bom.py")),
                    "--profile", str(profile), "--profile-sha256", sha256(raw),
                    "--source-commit", SOURCE, "--created", CREATED]
            output.write_bytes(subprocess.check_output(argv))
            subprocess.run([*argv, "--verify", str(output)], check=True)
            output.write_bytes(output.read_bytes() + b"\n")
            invalid = subprocess.run([*argv, "--verify", str(output)], capture_output=True)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn(b"differs from the reviewed runtime inputs", invalid.stderr)
