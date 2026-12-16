import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from import_v1 import digest, export_blob, transform


class ImportV1(unittest.TestCase):
    nodes = ("CREATE (:Rule {_dump_id: 'R', project: 'project', statement: 'guidance', mandatory: true});\n"
             "CREATE (:Approval {_dump_id: 'A', project: 'project', body: 'private-approval-phrase'});\n"
             "CREATE (:Decision {_dump_id: 'D', project: 'project', body: 'private-decision'});\n")
    edge = "MATCH (a {_dump_id: 'R'}), (b {_dump_id: 'D'}) CREATE (a)-[:SUPPORTS]->(b);\n"

    def read(self, text, pin=None):
        data = text.encode()
        return transform(data, "a"*40, pin or digest(data), "tenant", "project")

    def test_binding_quarantine_and_held_history(self):
        source = self.nodes + self.edge
        files, report = self.read(source)
        material = b"".join(payload for _, payload in files)
        self.assertNotIn(b"private-", material)
        rows = {r["legacy_id"]: r for _, payload in files for r in [json.loads(payload)]}
        self.assertEqual(rows["R"]["quarantined_claims"], ["mandatory"])
        self.assertEqual(rows["R"]["relationships"][0]["disposition"], "review_required")
        self.assertEqual(rows["A"]["disposition"], "archive")
        self.assertEqual(rows["D"]["disposition"], "review_required")
        self.assertEqual(self.read(source), (files, report))
        self.assertEqual(report["nodes"], 3)
        self.assertEqual(report["relationships"], 1)

    def test_git_export_ignores_uncommitted_files_and_checks_exact_digest(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            def git(*args):
                return subprocess.check_output(["git", "-C", scratch, *args])
            git("init", "-q")
            source = root / "writ-corpus.cypher"
            source.write_text(self.nodes)
            git("add", "writ-corpus.cypher")
            git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "freeze")
            commit = git("rev-parse", "HEAD").decode().strip()
            source.write_text("unreviewed working copy")
            self.assertEqual(export_blob(root, commit, digest(self.nodes.encode())), self.nodes.encode())
            with self.assertRaises(ValueError):
                export_blob(root, commit, "1"*64)

    def test_full_validation_before_import(self):
        for source in (self.nodes + self.nodes, self.nodes + self.edge * 2,
                       self.nodes + self.edge.replace("'D'", "'missing'"),
                       self.nodes.replace("project: 'project'", "project: 'other'", 1),
                       self.nodes.replace("project: 'project'", "project: 'project', tenant: 'foreign'", 1),
                       self.nodes.replace(":Approval", ":Session"),
                       self.nodes + self.edge.replace("SUPPORTS", "UNREVIEWED_RELATION"),
                       self.nodes.replace("mandatory: true", "ttl: 600"),
                       self.nodes.replace("mandatory: true", "privatePolicy: 'must erase'"),
                       self.nodes.replace("mandatory: true", "scope: 'restricted'"),
                       self.nodes.replace("mandatory: true", "provenance: {restricted: true}"),
                       self.nodes + self.edge.replace("]->", " {retained_until: 100}]->"), "MATCH (n) DELETE n;"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.read(source)
        with self.assertRaises(ValueError):
            self.read(self.nodes, "0"*64)
