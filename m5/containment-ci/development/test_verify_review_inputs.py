"""Exercise offline input reproduction using an isolated synthetic Git repository."""

import hashlib
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
VERIFY = runpy.run_path(str(HERE / "verify-review-inputs.py"))
MANIFEST = VERIFY["MANIFEST_PATH"]


class ReviewInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.checkout = Path(temporary.name) / "repo"
        self.checkout.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        manifest = self.checkout / MANIFEST
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes((HERE.parents[2] / MANIFEST).read_bytes())
        self.git("add", MANIFEST)
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD").decode().strip()
        tree = self.git("rev-parse", "HEAD^{tree}").decode().strip()
        head = self.git("commit-tree", tree, "-p", base, "-m", "head").decode().strip()
        source = self.git("commit-tree", tree, "-p", base, "-p", head, "-m", "merge").decode().strip()
        self.archive = self.checkout.parent / "source.tar"
        self.archive.write_bytes(self.git("archive", "--format=tar", source))
        self.image = self.checkout.parent / "image"
        self.image.write_bytes(b"synthetic, unbootable image")
        self.binding = {
            "repo": "infinri/Writ", "ref": "refs/heads/v2/architecture-rebuild", "pr": 1,
            "source_sha": source, "base_sha": base, "head_sha": head, "control_sha": base,
            "source_archive_sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            "image_sha256": hashlib.sha256(self.image.read_bytes()).hexdigest(),
            "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "issued": 100, "expires": 400, "run_id": "a" * 64,
        }

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.checkout, *args])

    def verify(self, changes=None, *, image=None):
        binding = VERIFY["encode"](self.binding | (changes or {}))
        return VERIFY["verify_inputs"](self.checkout, self.archive, binding, image)

    def test_verifies_exact_archive_and_optional_image_without_using_worktree(self):
        (self.checkout / MANIFEST).write_text("local changes")
        (self.checkout / "private-fixture").write_text("untracked")
        self.verify()
        self.verify(image=self.image)
        self.image.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "image digest"):
            self.verify(image=self.image)

    def test_rejects_reordered_merge_parents_or_wrong_archive_digest(self):
        with self.assertRaisesRegex(ValueError, "merge parents"):
            self.verify({"base_sha": self.binding["head_sha"], "head_sha": self.binding["base_sha"]})
        with self.assertRaisesRegex(ValueError, "bound digest"):
            self.verify({"source_archive_sha256": "d" * 64})
        with self.archive.open("ab") as stream:
            stream.write(b"trailing bytes")
        with self.assertRaisesRegex(ValueError, "canonical source archive|trusted checkout"):
            self.verify()

    def test_rejects_control_with_a_different_manifest(self):
        (self.checkout / MANIFEST).write_text("irrelevant manifest")
        self.git("add", MANIFEST)
        self.git("commit", "-qm", "different control")
        control = self.git("rev-parse", "HEAD").decode().strip()
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            self.verify({"control_sha": control})
