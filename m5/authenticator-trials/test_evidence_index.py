import json
import unittest

from evidence_index import CASES, EvidenceError, summarize, unique_object


def index():
    return {
        "run_id": "fixture-1",
        "source_sha": "0123456789abcdef" * 2 + "01234567",
        "device_class": "roaming_fido2",
        "cases": {
            case: {
                "status": "pending",
                "assertion_delivered": "unknown",
                "fresh_uv": "unknown",
                "evidence_ref": None,
            }
            for case in CASES
        },
        "verifier": {"non_uv_refusal": "unknown", "origin_refusal": "unknown"},
    }


class EvidenceIndexTest(unittest.TestCase):
    def test_pending_index_reports_all_cases_as_pending(self):
        result = summarize(index())
        self.assertEqual(result["case_counts"]["pending"], 9)
        self.assertEqual(result["verifier"]["origin_refusal"], "unknown")

    def test_browser_boundary_is_preserved_as_distinct_observation(self):
        record = index()
        record["device_class"] = "platform_passkey"
        record["cases"]["RA-07"].update(
            status="inconclusive",
            assertion_delivered="no",
            evidence_ref="readback-7",
        )
        record["verifier"]["origin_refusal"] = "not_reached"
        result = summarize(record)
        self.assertEqual(result["case_counts"]["inconclusive"], 1)
        self.assertEqual(result["verifier"]["origin_refusal"], "not_reached")
        self.assertEqual(result["device_class"], "platform_passkey")

    def test_observed_verifier_refusal_requires_delivery(self):
        record = index()
        record["cases"]["RA-06"].update(status="pass", evidence_ref="readback-6")
        record["verifier"]["non_uv_refusal"] = "observed"
        with self.assertRaisesRegex(EvidenceError, "confirmed assertion delivery"):
            summarize(record)
        record["cases"]["RA-06"].update(assertion_delivered="yes", fresh_uv="no")
        self.assertEqual(summarize(record)["verifier"]["non_uv_refusal"], "observed")

    def test_requires_exact_source_and_complete_rows(self):
        record = index()
        record["source_sha"] = "0123456"
        with self.assertRaisesRegex(EvidenceError, "full lowercase Git revision"):
            summarize(record)
        record = index()
        del record["cases"]["RA-04"]
        with self.assertRaisesRegex(EvidenceError, "cases must contain"):
            summarize(record)

    def test_rejects_nonlabel_references_and_unexpected_fields(self):
        record = index()
        row = record["cases"]["RA-05"]
        row.update(status="blocked", evidence_ref="https://example.invalid/path")
        with self.assertRaisesRegex(EvidenceError, "opaque local label"):
            summarize(record)
        row.update(evidence_ref="evidence-5", extra="unexpected")
        with self.assertRaisesRegex(EvidenceError, "documented fields"):
            summarize(record)

    def test_rejects_json_keys_repeated_after_decoding(self):
        with self.assertRaisesRegex(EvidenceError, "repeated JSON member"):
            json.loads(r'{"run_id": "first", "run\u005fid": "second"}', object_pairs_hook=unique_object)

    def test_pending_rows_have_no_evidence_reference_or_outcome(self):
        record = index()
        record["cases"]["RA-02"]["evidence_ref"] = "supplied-evidence"
        with self.assertRaisesRegex(EvidenceError, "pending with recorded observations"):
            summarize(record)


if __name__ == "__main__":
    unittest.main()
