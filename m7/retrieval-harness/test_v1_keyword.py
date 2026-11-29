from copy import deepcopy
import json
from unittest import TestCase

from v1_keyword import run
from evaluate import BASELINE, GOLDEN_DIGEST, INPUT_CONTRACT, PROJECTION, digest, queries_for, validate_run


class KeywordIndexProbe:
    def build(self, rows):
        self.rows = rows
        return len(rows)

    def search(self, query, limit):
        if limit != len(self.rows):
            raise AssertionError("adapter must consider all scoped candidates for budget")
        return [{"rule_id": row["rule_id"]} for row in self.rows]


class KeywordProjectionTest(TestCase):
    def test_run_preserves_scope_bytes_query_limit_and_source_id(self):
        golden = {"cases": [
            {"case_id": "one", "set": "rules/test", "query": "term", "expect": "rank", "expected_ids": ["short"]},
            {"case_id": "long", "set": "abstain/test", "query": "é" * 129, "expect": "abstain", "expected_ids": []},
        ]}
        corpus = [
            {"id": "long", "project": "rules", "text": "éé"},
            {"id": "short", "project": "rules", "text": "é"},
            {"id": "outside", "project": "other", "text": "a"},
        ]
        workload = {
            "contract": INPUT_CONTRACT, "baseline_commit": BASELINE, "golden_digest": GOLDEN_DIGEST,
            "projection": PROJECTION, "max_matches": 1, "context_bytes": 3, "corpus": corpus,
            "queries": queries_for(golden),
        }
        raw = json.dumps(workload).encode()
        report = run(raw, golden, KeywordIndexProbe, "test")
        lengths = {(row["project"], row["id"]): len(row["text"].encode()) for row in corpus}
        results = validate_run(report, digest(raw), workload, lengths)
        self.assertEqual(results["one"]["ids"], ["short"])
        self.assertEqual(results["long"]["status"], "query_limit")
        self.assertEqual(results["long"]["ids"], [])
        invalid_workload = deepcopy(workload)
        invalid_workload["queries"][0]["query"] = "altered"
        with self.assertRaisesRegex(ValueError, "frozen query set"):
            run(json.dumps(invalid_workload).encode(), golden, KeywordIndexProbe, "test")
