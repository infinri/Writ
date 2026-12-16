"""The engineering planning queue must bind the reviewed source inventory exactly."""
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "m0"))
from writ_m0.audit import cypher, v1source


AUDIT = ROOT / "docs/audit/m0"
QUEUE = ROOT / "docs/packs/software-engineering/v1-planning.csv"


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def read_proposals():
    entries = rows(QUEUE)
    indexed = {row["legacy_id"]: row for row in entries}
    assert len(indexed) == len(entries)
    assert list(indexed) == sorted(indexed)
    return indexed


def read_corpus():
    manifest = json.loads((AUDIT / "v1-corpus-manifest.json").read_text())
    source = ROOT / manifest["source"]
    raw = source.read_bytes() if source.is_file() else b""
    if v1source.sha256_hex(raw) != manifest["sha256"]:
        raw = v1source.read_blob(manifest["source"], manifest["baseline_commit"])
    assert v1source.sha256_hex(raw) == manifest["sha256"]
    return cypher.parse_corpus(raw.decode())


class EngineeringPackageQueue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proposals = read_proposals()
        cls.corpus = read_corpus()

    def test_exact_source_identity_and_m12_digest(self):
        proposals, corpus = self.proposals, self.corpus
        assert proposals.keys() == {node.dump_id for node in corpus.nodes}
        for node in corpus.nodes:
            row = proposals[node.dump_id]
            assert row["label"] == node.label
            canonical = json.dumps(node.props, ensure_ascii=False, sort_keys=True,
                                   allow_nan=False, separators=(",", ":")).encode()
            assert row["source_record_sha256"] == v1source.sha256_hex(canonical), node.dump_id


    def test_rule_routes_match_existing_inventory_and_worksheet(self):
        proposals = self.proposals
        rules = {k: v for k, v in proposals.items() if v["label"] == "Rule"}
        inventory = rows(AUDIT / "rule-disposition.csv")
        assert rules.keys() == {r["rule_id"] for r in inventory}
        for source in inventory:
            plan = rules[source["rule_id"]]
            assert plan["m0_affinity"] == source["pack_affinity"]
            assert plan["m0_proposal"] == source["disposition"]
            expected = "outside_package"
            if source["pack_affinity"] == "software-engineering":
                expected = {"advisory": "advisory_text",
                            "candidate_enforced": "evaluator_review"}[source["disposition"]]
            assert plan["proposed_use"] == expected, source["rule_id"]

        expected_refs = sorted((r["rule_id"], r["proposed_disposition"], file.stem)
                               for file in (AUDIT / "rule-review").glob("batch-*.csv")
                               for r in rows(file))
        assert sorted((k, v["m0_proposal"], v["m0_worksheet"]) for k, v in rules.items()) == expected_refs


    def test_knowledge_routes_and_abstraction_boundaries(self):
        proposals, corpus = self.proposals, self.corpus
        sources = defaultdict(set)
        for edge in corpus.edges:
            if edge.rel == "ABSTRACTS":
                sources[edge.src].add(edge.dst)
        allowed = {
            "AntiPattern": {"advisory_text", "workflow_design"},
            "Category": {"index_design", "outside_package"},
            "ForbiddenResponse": {"outside_package"},
            "Phase": {"workflow_design", "retire_host_mechanism"},
            "Playbook": {"workflow_design", "retire_host_mechanism", "outside_package"},
            "PressureScenario": {"example_design"},
            "Rationalization": {"example_design", "retire_host_mechanism"},
            "Skill": {"advisory_text", "workflow_design", "retire_host_mechanism", "outside_package"},
            "SubagentRole": {"task_design"},
            "Technique": {"advisory_text", "workflow_design", "outside_package"},
            "WorkedExample": {"example_design"},
        }
        for node in corpus.nodes:
            row = proposals[node.dump_id]
            if node.label == "Rule":
                continue
            assert not any(row[k] for k in ("m0_proposal", "m0_affinity", "m0_worksheet"))
            if node.label == "Abstraction":
                members = sources[node.dump_id]
                advisory = members and all(proposals[k]["proposed_use"] == "advisory_text" for k in members)
                assert row["proposed_use"] == ("advisory_summary" if advisory else "hold_summary")
            else:
                assert row["proposed_use"] in allowed[node.label], node.dump_id
