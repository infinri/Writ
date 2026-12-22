import hashlib
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest

from assemble_distribution import assemble, inventory


class ProductAssembly(unittest.TestCase):
    def test_exact_deliverables_reproduce_with_reviewed_modes(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            (root / "bin").mkdir()
            (root / "bin/service").write_bytes(b"build")
            (root / "config").write_bytes(b"config")
            (root / "unselected").write_bytes(b"private")
            files = {path: {"sha256": hashlib.sha256((root / path).read_bytes()).hexdigest(), "mode": mode}
                     for path, mode in (("config", "0644"), ("bin/service", "0755"))}
            first = root / "dist.tar"
            assemble(root, json.dumps(files), first)
            second = root / "second.tar"
            assemble(root, json.dumps(dict(reversed(files.items()))), second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            digest = hashlib.sha256(first.read_bytes()).hexdigest()
            bom = json.loads(inventory(root, json.dumps(files), digest, "2026-12-08T00:00:00Z"))
            self.assertEqual({c["name"]: c["hashes"][0]["content"] for c in bom["components"]},
                             {path: entry["sha256"] for path, entry in files.items()})
            with self.assertRaises(ValueError):
                inventory(root, json.dumps(files), "0" * 64, "2026-12-08T00:00:00Z")
            with tarfile.open(first) as archive:
                self.assertEqual([(m.name, m.mode) for m in archive], [("bin/service", 0o755), ("config", 0o644)])
            with self.assertRaises(FileExistsError):
                assemble(root, json.dumps(files), first)
            (root / "config").write_bytes(b"modified")
            failed = root / "failed"
            with self.assertRaises(ValueError):
                assemble(root, json.dumps(files), failed)
            self.assertFalse(failed.exists())
            (root / "link").symlink_to(root / "bin", target_is_directory=True)
            with self.assertRaises(OSError):
                assemble(root, json.dumps({"link/service": files["bin/service"]}), failed)
            self.assertFalse(failed.exists())
