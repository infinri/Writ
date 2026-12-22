import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from install_policy_compiler import NAME, install


class CompilerInstallTests(unittest.TestCase):
    def test_replacement_rollback_retry_and_durability_failure(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            prefix = root / "prefix"
            prefix.mkdir(mode=0o700)
            previous, candidate = root / "previous", root / "candidate"
            previous.write_bytes(b"prior compiler")
            candidate.write_bytes(b"candidate compiler")
            sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
            prior, next_digest = sha(previous), sha(candidate)
            self.assertEqual(install(prefix, previous, expected_sha256=prior, expected_current=None), prior)
            with self.assertRaisesRegex(ValueError, "prior"):
                install(prefix, candidate, expected_sha256=next_digest, expected_current=None)
            with self.assertRaisesRegex(ValueError, "digest"):
                install(prefix, previous, expected_sha256=next_digest, expected_current=prior)
            self.assertEqual(sha(prefix / NAME), prior)
            real_sync = os.fsync
            calls = 0

            def interrupted(fd):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("directory sync interrupted")
                real_sync(fd)

            with patch("install_policy_compiler.os.fsync", interrupted), self.assertRaises(OSError):
                install(prefix, candidate, expected_sha256=next_digest, expected_current=prior)
            self.assertEqual(install(prefix, candidate, expected_sha256=next_digest, expected_current=prior),
                             next_digest)
            self.assertEqual(install(prefix, previous, expected_sha256=prior, expected_current=next_digest), prior)
            self.assertEqual((prefix / NAME).read_bytes(), previous.read_bytes())
