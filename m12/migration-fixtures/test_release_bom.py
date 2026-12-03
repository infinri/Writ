import json
import unittest

from release_bom import cargo_input_bom, verify_cargo_input_bom
from release_evidence import Candidate, sha256


class ReleaseBomTests(unittest.TestCase):
    lockfile = b"""version = 4
[[package]]
name = "z-local"
version = "0.1.0"
[[package]]
name = "a-registry"
version = "1.2.3"
source = "registry+https://example.invalid"
checksum = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
"""

    def coordinates(self, raw=None):
        return {
            "candidate": Candidate("a" * 40, sha256(b"fixture"), "local"),
            "lockfile": self.lockfile if raw is None else raw,
            "expected_lock_sha256": sha256(self.lockfile if raw is None else raw),
            "toolchain": "1.99.1",
            "target": "x86_64-unknown-linux-gnu",
        }

    def test_inventory_is_canonical_and_bound_to_reviewed_coordinates(self):
        coordinates = self.coordinates()
        bom = cargo_input_bom(**coordinates)
        self.assertEqual(bom, cargo_input_bom(**coordinates))
        self.assertEqual([package["name"] for package in json.loads(bom)["packages"]],
                         ["a-registry", "z-local"])
        verify_cargo_input_bom(bom, expected_bom_sha256=sha256(bom), **coordinates)
        coordinates["target"] = "aarch64-unknown-linux-gnu"
        with self.assertRaisesRegex(ValueError, "candidate inputs"):
            verify_cargo_input_bom(bom, expected_bom_sha256=sha256(bom), **coordinates)

    def test_refuses_mutation_duplicate_packages_and_missing_checksums(self):
        coordinates = self.coordinates()
        coordinates["lockfile"] += b"\n"
        with self.assertRaisesRegex(ValueError, "reviewed bytes"):
            cargo_input_bom(**coordinates)
        duplicate = self.lockfile + self.lockfile[self.lockfile.index(b"[[package]]"):]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            cargo_input_bom(**self.coordinates(duplicate))
        without_checksum = self.lockfile[:self.lockfile.index(b"checksum")]
        with self.assertRaisesRegex(ValueError, "no checksum"):
            cargo_input_bom(**self.coordinates(without_checksum))

    def test_source_kind_and_lockfile_version_are_validated(self):
        for old, new in (
            (b"version = 4", b"version = 4.0"),
            (b"registry+https://example.invalid", b"unknown-source"),
            (b"registry+https://example.invalid", b"git+https://example.invalid"),
        ):
            raw = self.lockfile.replace(old, new)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                cargo_input_bom(**self.coordinates(raw))
        pinned = self.lockfile.replace(b"registry+https://example.invalid",
                                       b"git+https://example.invalid#" + b"b" * 40)
        self.assertIn(b"git+", cargo_input_bom(**self.coordinates(pinned)))

    def test_registry_checksum_requires_a_nonempty_source_location(self):
        for source in (b"registry+", b"sparse+"):
            raw = self.lockfile.replace(b"registry+https://example.invalid", source)
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "source location"):
                cargo_input_bom(**self.coordinates(raw))
