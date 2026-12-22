"""Conventional exact-candidate and inventory completeness tests."""

from dataclasses import replace
import json
import unittest

from release_evidence import CATEGORIES, Candidate, inventory, sha256, verify_inventory


class ReleaseEvidence(unittest.TestCase):
    def setUp(self):
        self.artifacts = {name: name.encode("ascii") for name in CATEGORIES}
        self.candidate = Candidate("a" * 40, sha256(self.artifacts["code_artifact"]), "local")
        self.raw = inventory(self.candidate, self.artifacts)

    def verify(self, *, artifacts=None, candidate=None, raw=None, expected_digest=None):
        verify_inventory(
            self.raw if raw is None else raw,
            self.artifacts if artifacts is None else artifacts,
            expected_candidate=self.candidate if candidate is None else candidate,
            expected_manifest_sha256=sha256(self.raw) if expected_digest is None else expected_digest,
        )

    def test_independent_inventory_check_and_deterministic_order(self):
        self.verify()
        self.assertEqual(inventory(self.candidate, dict(reversed(tuple(self.artifacts.items())))), self.raw)
        self.assertEqual([item["category"] for item in json.loads(self.raw)["artifacts"]], list(CATEGORIES))

    def test_rejects_incomplete_and_unexpected_categories(self):
        for category in CATEGORIES:
            with self.subTest(category=category), self.assertRaisesRegex(ValueError, "exactly"):
                self.verify(artifacts={key: value for key, value in self.artifacts.items() if key != category})
        with self.assertRaisesRegex(ValueError, "exactly"):
            self.verify(artifacts=self.artifacts | {"unsigned_signoff": b"placeholder"})
        with self.assertRaisesRegex(ValueError, "nonempty"):
            self.verify(artifacts=self.artifacts | {"test_matrix": b""})

    def test_rejects_wrong_source_build_and_profile(self):
        for mismatch in ({"source_commit": "b" * 40}, {"build_sha256": "c" * 64}, {"profile": "enterprise"}):
            with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                self.verify(candidate=replace(self.candidate, **mismatch))
        with self.assertRaisesRegex(ValueError, "expected build"):
            self.verify(artifacts=self.artifacts | {"code_artifact": b"other build"})

    def test_rejects_same_size_evidence_change_and_manifest_rewrite(self):
        with self.assertRaisesRegex(ValueError, "expected candidate or evidence bytes"):
            self.verify(artifacts=self.artifacts | {"test_matrix": b"weak_matrix"})
        changed = self.raw.removesuffix(b"\n")
        with self.assertRaisesRegex(ValueError, "expected digest"):
            self.verify(raw=changed)
        with self.assertRaisesRegex(ValueError, "expected candidate or evidence bytes"):
            self.verify(raw=changed, expected_digest=sha256(changed))


if __name__ == "__main__":
    unittest.main()
