"""Offline checks for deduplicating reviewed crate archive identities."""

from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import unittest


combined_crates = run_path(str(Path(__file__).with_name("prepare-crates.py")))["combined_crates"]


class CombinedCratesTests(unittest.TestCase):
    def lock(self, path, packages):
        registry = "registry+https://github.com/rust-lang/crates.io-index"
        path.write_text("version = 4\n" + "".join(
            f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
            f'source = "{registry}"\nchecksum = "{checksum}"\n'
            for name, version, checksum in packages
        ))
        return path

    def test_deduplicates_exact_archives_and_retains_distinct_versions(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            common = ("common", "1.0.0", "a" * 64)
            older = ("driver", "1.0.0", "b" * 64)
            newer = ("driver", "2.0.0", "c" * 64)
            first = self.lock(root / "first", [common, older])
            second = self.lock(root / "second", [common, newer])
            self.assertEqual(combined_crates([first, second]), [common, older, newer])

    def test_refuses_conflicting_checksums(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.lock(root / "first", [("driver", "1.0.0", "a" * 64)])
            second = self.lock(root / "second", [("driver", "1.0.0", "b" * 64)])
            with self.assertRaisesRegex(SystemExit, "conflicting Cargo.lock checksums"):
                combined_crates([first, second])
