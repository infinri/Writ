"""Check that the offline SME inventory tracks the publication manifest."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class MatrixInventoryTests(unittest.TestCase):
    def test_every_pinned_publication_row_has_one_review_entry(self):
        manifest = (ROOT / "host-supervised/required-results.json").read_bytes()
        validator = (ROOT / "host-supervised/gate_evidence.py").read_text()
        pinned = re.search(r'^MANIFEST = "([0-9a-f]{64})"$', validator, re.MULTILINE)
        self.assertIsNotNone(pinned)
        self.assertEqual(hashlib.sha256(manifest).hexdigest(), pinned[1])

        expected = json.loads(manifest)
        self.assertEqual(len(expected), 48)
        self.assertEqual(len(set(expected)), 48)
        inventory = (ROOT / "guest/MATRIX-INVENTORY.md").read_text()
        rows = re.findall(r"^\| ([A-Z][A-Z0-9-]+) \| ([^|]+?) \| (.+) \|$", inventory, re.MULTILINE)
        self.assertEqual(Counter(row[0] for row in rows), Counter(expected))
        statuses = Counter(status for _, status, _ in rows)
        self.assertLessEqual(set(statuses), {"Implementation complete", "Partial", "Diagnostic only"})
        summary = re.search(
            r"has (\d+) implementation-complete rows,\s*(\d+) partial rows, "
            r"(\d+) diagnostic-only rows",
            inventory,
        )
        self.assertIsNotNone(summary)
        self.assertEqual(tuple(map(int, summary.groups())),
                         tuple(statuses[label] for label in ("Implementation complete", "Partial", "Diagnostic only")))
