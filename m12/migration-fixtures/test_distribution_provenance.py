import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory

from assemble_distribution import assemble

SCRIPT = Path(__file__).with_name("distribution_provenance.py")


class SignedDistribution(unittest.TestCase):
    def test_admitted_signer_and_exact_release_inputs(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            signing_home = root / "disposable-signer"
            signing_home.mkdir(mode=0o700)
            gpg = ["gpg", "--no-options", "--batch", "--homedir", str(signing_home)]
            self.addCleanup(subprocess.run, ["gpgconf", "--homedir", str(signing_home), "--kill", "gpg-agent"],
                            capture_output=True)
            subprocess.run([*gpg, "--passphrase", "", "--quick-generate-key", "Writ disposable test",
                            "ed25519", "sign", "1d"], capture_output=True, check=True)
            keys = subprocess.check_output([*gpg, "--with-colons", "--fingerprint"], stderr=subprocess.DEVNULL)
            signer = next(row.split(b":")[9].decode() for row in keys.splitlines() if row.startswith(b"fpr:"))
            ring = root / "public.gpg"
            ring.write_bytes(subprocess.check_output([*gpg, "--export", signer]))
            stage = root / "stage"
            stage.mkdir()
            (stage / "service").write_bytes(b"selected build")
            files = root / "files.json"
            files.write_text(json.dumps({"service": {
                "sha256": hashlib.sha256(b"selected build").hexdigest(), "mode": "0755"}}))
            archive = root / "writ.tar"
            assemble(stage, files.read_bytes(), archive)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            base = [sys.executable, "-B", str(SCRIPT), "--root", str(stage), "--files", str(files),
                    "--archive", str(archive), "--sha256", digest, "--source-commit", "1" * 40,
                    "--profile", "local", "--builder", "urn:writ:test:builder"]
            payload = subprocess.check_output([*base, "prepare"])
            self.assertEqual(json.loads(payload)["subject"], [{"name": "writ.tar", "digest": {"sha256": digest}}])
            sig = root / "release.sig"
            subprocess.run([*gpg, "--detach-sign", "--digest-algo", "SHA256", "--output", str(sig)],
                           input=payload, capture_output=True, check=True)
            verify = [*base, "verify", "--signature", str(sig), "--keyring", str(ring),
                      "--keyring-sha256", hashlib.sha256(ring.read_bytes()).hexdigest(), "--signer", signer]
            self.assertEqual(subprocess.check_output(verify), payload)
            for flag, other in (("--source-commit", "2" * 40), ("--profile", "enterprise"),
                                ("--builder", "urn:writ:test:other"), ("--signer", "F" * 40),
                                ("--keyring-sha256", "0" * 64)):
                with self.subTest(flag=flag):
                    altered = verify.copy()
                    altered[altered.index(flag) + 1] = other
                    result = subprocess.run(altered, capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, b"")
            with archive.open("ab") as stream:
                stream.write(b"substitution")
            result = subprocess.run(verify, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"delivered archive differs", result.stderr)
