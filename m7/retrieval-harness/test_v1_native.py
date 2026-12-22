import asyncio
import hashlib
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from v1_native import placed_document_ids, run, select_ids, verify_runtime, verify_sources


class NativeAdapterTests(unittest.TestCase):
    def test_refuses_changed_binding_before_accessing_workload_or_graph(self):
        with self.assertRaisesRegex(ValueError, "binding digest"):
            asyncio.run(run(b"", None, repo=None, db=None, model_dir=None,
                            binding_raw=b"substitution", binding_digest="sha256:" + "0" * 64))

    def test_refuses_different_source_before_loading_v1(self):
        with self.assertRaisesRegex(ValueError, "runtime source"):
            verify_runtime(None, Path("."), {"source": "different"})

    def test_chunk_projection_preserves_first_admitted_order_and_budgets(self):
        corpus = {("docs", "a"): 3, ("docs", "b"): 6, ("docs", "c"): 2}
        budgets = {"context_bytes": 5, "max_matches": 2}
        self.assertEqual(select_ids(["a", "a", "b", "c"], "docs", corpus, budgets), ["a", "c"])
        with self.assertRaisesRegex(ValueError, "out-of-projection"):
            select_ids(["a"], "rules", corpus, budgets)

    def test_exact_placed_ids_survive_duplicate_or_shortened_heads(self):
        chunks = [{"id": str(i), "project": "trial", "doc_id": f"docs/{i}.md",
                   "path": f"docs/{i}.md"} for i in range(3)]
        response = {"chunks": chunks}
        entries = [{"id": "2", "head": "same"}, {"id": "0", "head": "same"}]
        self.assertEqual(placed_document_ids(response, entries, "trial"), ["docs/2.md", "docs/0.md"])
        self.assertEqual(placed_document_ids(response, [], "trial"), [])
        for invalid in ([{"id": "missing"}], [entries[0], entries[0]]):
            with self.assertRaisesRegex(ValueError, "chunk IDs"):
                placed_document_ids(response, invalid, "trial")
        chunks[0]["path"] = "docs/substitute.md"
        with self.assertRaisesRegex(ValueError, "document chunk"):
            placed_document_ids(response, entries, "trial")

    def test_untracked_package_cannot_shadow_a_pinned_module(self):
        blob = hashlib.sha1(b"blob 0\0", usedforsecurity=False).hexdigest()
        tree = f"100644 blob {blob}\twrit/ranking.py\0".encode()
        with tempfile.TemporaryDirectory() as directory, patch("v1_native.git_read", return_value=tree):
            pkg = Path(directory) / "writ"
            pkg.mkdir()
            (pkg / "ranking.py").touch()
            verify_sources(None, pkg)
            (pkg / "ranking").mkdir()
            (pkg / "ranking/__init__.py").touch()
            with self.assertRaisesRegex(ValueError, "unexpected V1 module"):
                verify_sources(None, pkg)
