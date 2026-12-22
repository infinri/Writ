import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from preflight import PINNED_HOST_VERSION, PreflightError, ROLES, verify


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        self.checkout = base / "source"
        self.checkout.mkdir()
        self.git("init", "--quiet", "--object-format=sha1")
        self.tracked = self.checkout / "README.md"
        self.tracked.write_text("Fixture\n")
        self.git("add", "README.md")
        self.git(
            "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "fixture",
        )
        self.manifest = base / "staging.json"
        self.files = {}
        hashes = {}
        for name in ROLES:
            path = base / name
            raw = ("synthetic " + name).encode()
            path.write_bytes(raw)
            self.files[name] = path
            hashes[name] = hashlib.sha256(raw).hexdigest()
        self.settings = {
            "version": 1,
            "source_commit": self.git("rev-parse", "HEAD").strip(),
            "claude_code_version": PINNED_HOST_VERSION,
            "sha256": hashes,
        }
        self.write_manifest()

    def git(self, *arguments):
        return subprocess.check_output(
            ["git", "-C", self.checkout, *arguments], text=True,
        )

    def write_manifest(self):
        self.manifest.write_text(json.dumps(self.settings))

    def test_cli_returns_only_verified_stage_bindings(self):
        args = [sys.executable, "-B", Path(__file__).with_name("preflight.py"),
                self.manifest, self.checkout]
        for name, path in self.files.items():
            args.extend(("--" + name.replace("_", "-"), path))
        result = json.loads(subprocess.check_output(args, timeout=10))
        self.assertEqual(result, {
            "staging_inputs": "verified",
            "source_commit": self.settings["source_commit"],
            "claude_code_version": PINNED_HOST_VERSION,
            "sha256": self.settings["sha256"],
        })

    def test_refuses_wrong_artifact_or_symlink(self):
        file = self.files["adapter"]
        data = file.read_bytes()
        file.write_bytes(b"substitution")
        with self.assertRaisesRegex(PreflightError, "adapter digest"):
            verify(self.manifest, self.checkout, self.files)
        file.unlink()
        other = file.with_name("same-bytes")
        other.write_bytes(data)
        file.symlink_to(other)
        with self.assertRaisesRegex(PreflightError, "cannot read adapter"):
            verify(self.manifest, self.checkout, self.files)

    def test_refuses_dirty_or_different_source(self):
        original = self.tracked.read_bytes()
        self.tracked.write_bytes(b"changed")
        with self.assertRaisesRegex(PreflightError, "clean checkout"):
            verify(self.manifest, self.checkout, self.files)
        self.tracked.write_bytes(original)
        self.settings["source_commit"] = "f" * 40
        self.write_manifest()
        with self.assertRaisesRegex(PreflightError, "checkout commit"):
            verify(self.manifest, self.checkout, self.files)

    def test_refuses_index_flags_that_hide_tracked_changes(self):
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                self.git("update-index", "--" + flag, "README.md")
                with self.assertRaisesRegex(PreflightError, "hidden tracked entries"):
                    verify(self.manifest, self.checkout, self.files)
                self.git("update-index", "--no-" + flag, "README.md")

    def test_refuses_artifact_replaced_during_hashing(self):
        from preflight import file_digest

        path = self.files["adapter"]
        digest = hashlib.file_digest

        def replace_then_return(source, algorithm):
            result = digest(source, algorithm)
            path.rename(path.with_name("original-adapter"))
            path.write_bytes(b"replacement")
            return result

        with patch("preflight.hashlib.file_digest", side_effect=replace_then_return):
            with self.assertRaisesRegex(PreflightError, "changed during verification"):
                file_digest(path)

    def test_refuses_duplicate_fields_or_wrong_host_version(self):
        original = self.manifest.read_text()
        self.manifest.write_text(original.replace('"version": 1', '"version": 1, "version": 1'))
        with self.assertRaisesRegex(PreflightError, "duplicate manifest field"):
            verify(self.manifest, self.checkout, self.files)
        self.settings["claude_code_version"] = "2.1.319"
        self.write_manifest()
        with self.assertRaisesRegex(PreflightError, "invalid manifest contract"):
            verify(self.manifest, self.checkout, self.files)


if __name__ == "__main__":
    unittest.main()
