from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase

from evaluate import (
    BASELINE, GOLDEN_DIGEST, INPUT_CONTRACT, PROJECTION, RUN_CONTRACT,
    digest, queries_for, read_held_out, score,
)


class EvaluationTest(TestCase):
    def setUp(self):
        self.golden = {"cases": [
            {"case_id": "q1", "set": "rules/a", "query": "one", "expect": "rank",
             "expected_ids": ["one", "two"]},
            {"case_id": "q2", "set": "abstain/a", "query": "three", "expect": "abstain",
             "expected_ids": []},
        ]}
        self.workload = {
            "contract": INPUT_CONTRACT, "baseline_commit": BASELINE, "golden_digest": GOLDEN_DIGEST,
            "projection": PROJECTION, "max_matches": 2, "context_bytes": 9,
            "queries": queries_for(self.golden),
            "corpus": [
                {"id": item, "project": project, "text": item}
                for project, item in (("rules", "one"), ("rules", "two"), ("rules", "three"),
                                      ("other", "secret"))
            ],
        }
        self.raw = json.dumps(self.workload, sort_keys=True).encode()
        self.candidate = {
            "contract": RUN_CONTRACT, "input_digest": digest(self.raw), "engine": "candidate",
            "peak_rss_kib": 30, "setup_ns": 20,
            "results": [
                {"case_id": "q1", "status": "completed", "ids": ["one", "two"], "latency_ns": 9},
                {"case_id": "q2", "status": "completed", "ids": [], "latency_ns": 3},
            ],
        }

    def test_pairing_uses_the_same_frozen_cases_and_digest(self):
        reference = deepcopy(self.candidate)
        reference["engine"] = "synthetic-reference"
        reference["results"][0]["ids"] = ["three", "two"]
        reference["results"][1]["status"] = "query_limit"
        reference["results"].reverse()
        report = score(self.raw, self.golden, self.candidate, reference)
        self.assertEqual(report["candidate"]["performance"]["p95_ns"], 9)
        self.assertEqual(report["reference"]["query_limit_cases"], ["q2"])
        paired = report["paired_candidate_minus_reference"]
        self.assertEqual(paired["rules/a"]["rr@5"], {"mean": 0.5, "n": 1})
        self.assertEqual(paired["rules/a"]["recall@10"], {"mean": 0.5, "n": 1})
        self.assertEqual(paired["abstain/a"]["abstained"], {"mean": 1, "n": 1})
        self.assertEqual(report["hit_at_5_changes"], [])
        self.assertEqual(report["first_relevant_rank_changes"], [{
            "case_id": "q1", "set": "rules/a", "candidate_rank": 1, "reference_rank": 2,
            "candidate_status": "completed", "reference_status": "completed",
        }])

    def test_rank_changes_distinguish_an_unreturned_target_from_a_refusal(self):
        reference = deepcopy(self.candidate)
        reference["results"][0]["ids"] = ["three"]
        self.candidate["results"][0].update(ids=[], status="query_limit")
        report = score(self.raw, self.golden, self.candidate, reference)
        self.assertEqual(report["first_relevant_rank_changes"], [{
            "case_id": "q1", "set": "rules/a", "candidate_rank": None, "reference_rank": None,
            "candidate_status": "query_limit", "reference_status": "completed",
        }])

    def test_independently_pinned_cohort_requires_new_queries_and_valid_labels(self):
        case = {"case_id": "external", "set": "held-out/ambiguous", "query": "A different question",
                "expect": "rank", "expected_ids": ["two"]}
        def encode(row):
            return json.dumps({"contract": "writ-retrieval-held-out/1", "cases": [row]}).encode()

        raw = encode(case)
        with self.assertRaisesRegex(ValueError, "pinned held-out labels"):
            read_held_out(self.golden, raw)
        verified = read_held_out(self.golden, raw, expected_digest=digest(raw))
        self.assertEqual((verified["cases"], verified["held_out_digest"]), ([case], digest(raw)))
        known_case = json.loads(Path(__file__).with_name("held-out.json").read_bytes())["cases"][0]
        repeated_query = "  ".join(known_case["query"].upper().split())
        for fields, error in (({"query": " ONE "}, "new identifiers and wording"),
                              ({"query": repeated_query}, "new identifiers and wording"),
                              ({"expected_ids": []}, "invalid held-out relevance labels"),
                              ({"expect": "abstain"}, "invalid held-out relevance labels")):
            modified = encode(case | fields)
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, error):
                read_held_out(self.golden, modified, expected_digest=digest(modified))
        with self.assertRaisesRegex(ValueError, "pinned held-out labels"):
            read_held_out(self.golden, raw + b" ", expected_digest=digest(raw))

    def test_rejects_incomplete_different_scope_or_different_input_runs(self):
        for defect, expected in (
            ({"ids": ["secret"]}, "incorrectly scoped"),
            ({"ids": ["one", "one"]}, "invalid result list"),
            ({"ids": ["one", "three", "two"]}, "invalid result list"),
            ({"status": "query_limit"}, "invalid run status"),
            ({"latency_ns": -1}, "invalid performance"),
        ):
            with self.subTest(defect=defect):
                reference = deepcopy(self.candidate)
                reference["results"][0].update(defect)
                with self.assertRaisesRegex(ValueError, expected):
                    score(self.raw, self.golden, self.candidate, reference)
        reference = deepcopy(self.candidate)
        reference["results"].pop()
        with self.assertRaisesRegex(ValueError, "missing golden queries"):
            score(self.raw, self.golden, self.candidate, reference)
        reference["input_digest"] = "sha256:" + "f" * 64
        with self.assertRaisesRegex(ValueError, "workload digest"):
            score(self.raw, self.golden, self.candidate, reference)

    def test_rejects_query_changes_and_over_budget_rankings(self):
        modified = deepcopy(self.workload)
        modified["queries"][0]["query"] = "amended"
        with self.assertRaisesRegex(ValueError, "frozen query set"):
            score(json.dumps(modified).encode(), self.golden, self.candidate)
        modified = deepcopy(self.workload)
        modified["context_bytes"] = 5
        raw = json.dumps(modified).encode()
        candidate = deepcopy(self.candidate)
        candidate["input_digest"] = digest(raw)
        with self.assertRaisesRegex(ValueError, "exceeds byte budget"):
            score(raw, self.golden, candidate)

    def test_completion_obeys_the_utf8_query_limit(self):
        for length in (128, 129):
            with self.subTest(length=length):
                golden = deepcopy(self.golden)
                golden["cases"][0]["query"] = "é" * length
                workload = {**self.workload, "queries": queries_for(golden)}
                raw = json.dumps(workload).encode()
                candidate = deepcopy(self.candidate)
                candidate["input_digest"] = digest(raw)
                if length == 128:
                    score(raw, golden, candidate)
                    continue
                with self.assertRaisesRegex(ValueError, "exceeds query byte limit"):
                    score(raw, golden, candidate)
                candidate["results"][0].update(ids=[], status="query_limit")
                self.assertEqual(score(raw, golden, candidate)["candidate"]["query_limit_cases"], ["q1"])

    def test_repeats_preserve_rankings_and_report_process_medians(self):
        repeat = deepcopy(self.candidate)
        repeat["setup_ns"] = 30
        repeat["peak_rss_kib"] = 34
        repeat["results"][0]["latency_ns"] = 11
        repeat["results"].reverse()
        report = score(self.raw, self.golden, self.candidate, candidate_repeats=[repeat])
        self.assertEqual(report["candidate"]["repeated_performance"]["median"],
                         {"setup_ns": 25, "peak_rss_kib": 32, "p95_ns": 10})
        repeat["results"][0]["status"] = "query_limit"
        with self.assertRaisesRegex(ValueError, "ranking or refusal differs"):
            score(self.raw, self.golden, self.candidate, candidate_repeats=[repeat])
        repeat["engine"] = "another-engine"
        with self.assertRaisesRegex(ValueError, "engine differs"):
            score(self.raw, self.golden, self.candidate, candidate_repeats=[repeat])
        with self.assertRaisesRegex(ValueError, "require an initial reference"):
            score(self.raw, self.golden, self.candidate, reference_repeats=[repeat])
