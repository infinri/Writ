"""Conventional tests for deterministic and scoped migration dry runs."""

import hashlib
import json
import unittest

from migration_plan import plan_export


class Migration(unittest.TestCase):
    commit = "a" * 40

    def setUp(self):
        self.records = [
            {"id": ident, "kind": kind, "tenant": "t-1", "project": "p-1"}
            for ident, kind in (("z_rule", "enforcement"), ("a_doctrine", "doctrine"),
                                ("h_phrase", "approval"), ("d_previous", "decision"))
        ]
        self.edges = [{"type": "SUPPORTS", "source": "a_doctrine", "target": "z_rule"}]

    def candidate(self):
        data = {"source_commit": self.commit, "records": self.records, "relationships": self.edges}
        return json.dumps(data).encode("utf-8")

    def plan(self, raw, **overrides):
        expected = {"source_commit": self.commit, "source_digest": hashlib.sha256(raw).hexdigest(),
                    "tenant": "t-1", "project": "p-1"}
        return plan_export(raw, **(expected | overrides))

    def test_deterministic_dry_run_classifies_legacy_authority(self):
        raw = self.candidate()
        result = self.plan(raw)
        self.assertEqual(self.plan(raw), result)
        self.assertEqual(result["source_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["records"], [
            {"legacy_id": "a_doctrine", "disposition": "advisory_knowledge"},
            {"legacy_id": "d_previous", "disposition": "review_required"},
            {"legacy_id": "h_phrase", "disposition": "archive"},
            {"legacy_id": "z_rule", "disposition": "quarantine"},
        ])
        self.assertEqual(result["relationships"], [
            self.edges[0] | {"disposition": "review_required"},
        ])
        self.records.reverse()
        self.assertEqual(self.plan(self.candidate())["records"], result["records"])

    def test_refuses_digest_commit_and_duplicate_field_mismatch(self):
        raw = self.candidate()
        with self.assertRaisesRegex(ValueError, "reviewed source binding"):
            self.plan(raw, source_digest="b" * 64)
        with self.assertRaisesRegex(ValueError, "reviewed source binding"):
            self.plan(raw, source_commit="b" * 40)
        with self.assertRaisesRegex(ValueError, "duplicate fixture field"):
            self.plan(b'{"source_commit":"first",' + raw[1:])

    def test_rejects_implicit_scope_and_unmapped_relationships(self):
        raw = self.candidate()
        for scope in ({"tenant": "t-2"}, {"project": ""}):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                self.plan(raw, **scope)
        self.edges[0]["target"] = "missing"
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.plan(self.candidate())

    def test_rejects_duplicate_id_and_extra_security_claim_fields(self):
        self.records.append(self.records[0] | {"kind": "doctrine"})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.plan(self.candidate())
        self.records.pop()
        self.records[0]["grant"] = "legacy-token"
        with self.assertRaisesRegex(ValueError, "unexpected fixture record fields"):
            self.plan(self.candidate())

    def test_only_resolved_doctrine_relationships_are_advisory(self):
        self.records.append({"id": "b_doctrine", "kind": "doctrine", "tenant": "t-1", "project": "p-1"})
        advisory = {"type": "RELATED_TO", "source": "a_doctrine", "target": "b_doctrine"}
        self.edges.append(advisory)
        relationships = self.plan(self.candidate())["relationships"]
        self.assertIn(advisory | {"disposition": "advisory_knowledge"}, relationships)
        self.assertIn(self.edges[0] | {"disposition": "review_required"}, relationships)
        self.edges.append(dict(advisory))
        with self.assertRaisesRegex(ValueError, "duplicate fixture relationship"):
            self.plan(self.candidate())


if __name__ == "__main__":
    unittest.main()
