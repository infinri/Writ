import hashlib
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("fault_artifacts", Path(__file__).with_name("fault-artifacts.py"))
artifacts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(artifacts)


class FaultArtifactsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.stage = root / "stage"
        self.stage.mkdir(mode=0o700)
        source = root / "source"
        source.mkdir()
        self.git(source, "init", "-q")
        for name in artifacts.REFERENCE_PATHS:
            file = source / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(name + "\n")
            staged = self.stage / name
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(file.read_bytes())
        self.git(source, "add", ".")
        self.git(source, "-c", "user.name=Probe", "-c", "user.email=probe@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        self.commit = self.git(source, "rev-parse", "HEAD").decode().strip()
        (self.stage / "source.tar").write_bytes(self.git(source, "archive", "--format=tar", "HEAD"))
        (self.stage / "commit.txt").write_text(self.commit + "\n")
        (self.stage / "faults").mkdir()
        header = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\0\x3e\0"
        for name in artifacts.BINARIES + artifacts.FAULT_PATHS:
            path = self.stage / name
            path.write_bytes(header + name.encode())
            path.chmod(0o755)
        self.manifest = self.stage / "SHA256SUMS"

    def git(self, path, *args):
        return subprocess.check_output(["/usr/bin/git", "-C", path, *args], stderr=subprocess.DEVNULL)

    def record_checksums(self):
        files = artifacts.REQUIRED | artifacts.REFERENCE_PATHS
        raw = "".join(
            f"{hashlib.sha256((self.stage / name).read_bytes()).hexdigest()}  ./{name}\n"
            for name in sorted(files)
        ).encode()
        self.manifest.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def test_exact_source_and_role_digests(self):
        result = artifacts.verify(self.stage, self.commit, self.record_checksums())
        self.assertEqual(result["commit"], self.commit)
        for name in artifacts.BINARIES:
            self.assertNotEqual(result["ordinary"][name], result["fault"][name])

    def test_modified_trial_fails_even_with_new_manifest(self):
        (self.stage / "m5/reference-vm/trial.sh").write_text("different trial\n")
        with self.assertRaisesRegex(ValueError, "differs from source archive"):
            artifacts.verify(self.stage, self.commit, self.record_checksums())

    def test_duplicate_role_or_missing_pair_is_rejected(self):
        fault = self.stage / artifacts.FAULT_PATHS[0]
        fault.write_bytes((self.stage / artifacts.BINARIES[0]).read_bytes())
        with self.assertRaisesRegex(ValueError, "distinct role digests"):
            artifacts.verify(self.stage, self.commit, self.record_checksums())
        raw = self.manifest.read_bytes().splitlines()
        edited = b"\n".join(line for line in raw if not line.endswith(artifacts.FAULT_PATHS[0].encode()))
        self.manifest.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, "both launcher pairs"):
            artifacts.verify(self.stage, self.commit, hashlib.sha256(edited).hexdigest())

    def test_rejects_replaced_and_untrusted_files(self):
        expected = self.record_checksums()
        fault = self.stage / artifacts.FAULT_PATHS[0]
        fault.chmod(0o775)
        with self.assertRaisesRegex(ValueError, "unprotected staging file"):
            artifacts.verify(self.stage, self.commit, expected)
        fault.chmod(0o755)
        original = fault.with_suffix(".orig")
        fault.rename(original)
        fault.symlink_to(original.name)
        with self.assertRaises(OSError):
            artifacts.verify(self.stage, self.commit, expected)
        with self.assertRaisesRegex(ValueError, "reviewed digest"):
            artifacts.verify(self.stage, self.commit, "0" * 64)


if __name__ == "__main__":
    unittest.main()
