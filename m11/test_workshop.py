from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from workshop import manage, publish, register

EXAMPLE = Path(__file__).resolve().parent / "examples/catalog"


class PackageWorkflow(unittest.TestCase):
    def test_author_register_run_and_reopen(self):
        with tempfile.TemporaryDirectory() as path:
            state = Path(path) / "state"
            package = Path(path) / "package"
            package.mkdir()
            manifest = json.loads((EXAMPLE / "manifest.json").read_text())
            manifest["workflows"][0].update(workflow_id="find-source", task_type="archive.find")
            manifest["task_types"] = ["archive.find"]
            (package / "manifest.json").write_text(json.dumps(manifest))
            (package / "artifact.schema.json").write_bytes((EXAMPLE / "artifact.schema.json").read_bytes())
            enabled = register(state, package)
            pack = {"pack_id": manifest["pack_id"], "pack_version": manifest["version"]}
            key = dict(pack, run_id="read-1")
            request = dict(key, workflow_id="find-source", query="basalt")
            source = EXAMPLE / "source.txt"

            def run(fields, role="viewer"):
                return manage(state, "packs.run", role, fields, source)["result"]

            with self.assertRaisesRegex(ValueError, "NOT_FOUND"):
                run(request, "author")
            with self.assertRaisesRegex(ValueError, "NOT_FOUND"):
                run(dict(request, workflow_id="undefined"))
            with self.assertRaisesRegex(ValueError, "UNAVAILABLE"):
                manage(state, "packs.run", "viewer", request)
            with ThreadPoolExecutor(max_workers=2) as pool:
                receipt, retry = pool.map(run, (request, request))
            self.assertEqual(receipt, retry)
            self.assertEqual(receipt["artifact"]["matches"], ["sha256:" + hashlib.sha256(source.read_bytes()).hexdigest()])
            self.assertEqual(receipt["envelope_digest"], enabled["envelope_digest"])
            self.assertEqual(run(request), receipt)
            with self.assertRaisesRegex(ValueError, "REVISION_CONFLICT"):
                run(dict(request, query="tapestry"))
            self.assertEqual(run(dict(request, run_id="read-2", query="tapestry"))["artifact"]["matches"], [])
            publish(state, "packs", "disable", dict(pack, expected_revision=enabled["revision"]))
            with self.assertRaisesRegex(ValueError, "NOT_FOUND"):
                run(dict(request, run_id="read-3"))
            self.assertEqual(manage(state, "packs.result", "viewer", key)["result"], receipt)

    def test_contract_mismatch_rolls_back_and_gates_are_preserved(self):
        with tempfile.TemporaryDirectory() as path:
            directory = Path(path)
            package = directory / "package"
            package.mkdir()
            manifest = json.loads((EXAMPLE / "manifest.json").read_text())
            (package / "manifest.json").write_text(json.dumps(manifest))
            schema = json.loads((EXAMPLE / "artifact.schema.json").read_text())
            schema["properties"]["matches"]["maxItems"] = 0
            (package / "artifact.schema.json").write_text(json.dumps(schema))
            state = directory / "state"
            register(state, package)
            key = {"pack_id": "sample-pack", "pack_version": "1.0.0", "run_id": "schema"}
            run = dict(key, workflow_id="locate", query="basalt")
            with self.assertRaisesRegex(ValueError, "INVALID_PACK"):
                manage(state, "packs.run", "viewer", run, EXAMPLE / "source.txt")
            with self.assertRaisesRegex(ValueError, "NOT_FOUND"):
                manage(state, "packs.result", "viewer", key)
            run["query"] = "pottery"
            self.assertEqual(manage(state, "packs.run", "viewer", run, EXAMPLE / "source.txt")["result"]["artifact"], {"matches": []})
            manifest["workflows"][0]["human_gates"] = ["review-signoff"]
            (package / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "UNSUPPORTED"):
                register(directory / "gated", package)
