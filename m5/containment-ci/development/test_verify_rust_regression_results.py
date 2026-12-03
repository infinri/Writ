"""Exercise transferred regression results using disposable synthetic records."""

import hashlib
from pathlib import Path
import re
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
VERIFY = runpy.run_path(str(HERE / "verify-rust-regression-results.py"))
COMMIT = "a" * 40
ARCHIVE = "b" * 64


class RustRegressionResultsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source = self.directory / "source-id"
        self.source.write_text(f"verified guest source commit: {COMMIT}\nsource tar SHA-256: {ARCHIVE}\n")
        (self.directory / "preflight.log").write_text("synthetic preflight\n")
        self.summary = self.directory / "gates.tsv"
        self.manifest = self.directory / "SHA256SUMS"

    def seal(self):
        self.manifest.write_text("".join(
            f"{hashlib.sha256(record.read_bytes()).hexdigest()}  ./{record.name}\n"
            for record in sorted(self.directory.iterdir()) if record != self.manifest
        ))

    def verify(self, commit=COMMIT, archive=ARCHIVE):
        return VERIFY["verify"](self.directory, commit, archive)

    def successful_run(self):
        self.summary.write_text("".join(f"{gate}\tPASS\n" for gate in VERIFY["GATES"]))
        for name in (*VERIFY["REPORTS"].values(), *(gate + ".log" for gate in VERIFY["GATES"])):
            (self.directory / name).write_bytes(b"synthetic result\n")
        self.seal()

    def test_inventory_matches_runner(self):
        runner = (HERE / "verify-pinned-rust.sh").read_text()
        commands = re.findall(r"^[ \t]*(?:if )?run_(gate|required_tests) ([a-z-]+) ", runner, re.MULTILINE)
        gates = [name for kind, gate in commands
                 for name in ((gate, gate + "-count") if kind == "required_tests" else (gate,))]
        self.assertEqual(tuple(gates), VERIFY["GATES"])

    def test_complete_evidence_matches_only_the_reviewed_source(self):
        self.successful_run()
        self.assertEqual(self.verify(), {})
        with self.assertRaisesRegex(ValueError, "differs from the independently reviewed source"):
            self.verify(commit="c" * 40)
        with self.assertRaisesRegex(ValueError, "differs from the independently reviewed source"):
            self.verify(archive="d" * 64)
        (self.directory / "workspace-tests.log").write_bytes(b"modified log\n")
        with self.assertRaisesRegex(ValueError, "checksum mismatch: workspace-tests.log"):
            self.verify()

    def test_preflight_only_and_failed_gates_remain_incomplete(self):
        self.seal()
        self.assertEqual(self.verify(), dict.fromkeys(VERIFY["GATES"], "MISSING"))
        self.summary.write_text("format\tPASS\nlint\tFAIL\nclosure-report\tSKIP\n")
        for gate in ("format", "lint"):
            (self.directory / (gate + ".log")).write_bytes(b"synthetic output\n")
        self.seal()
        outcomes = self.verify()
        self.assertNotIn("format", outcomes)
        self.assertEqual(outcomes["lint"], "FAIL")
        self.assertEqual(outcomes["closure-report"], "SKIP")

    def test_duplicate_and_missing_claimed_gate_artifacts_are_rejected(self):
        self.successful_run()
        with self.summary.open("a") as summary:
            summary.write("format\tPASS\n")
        self.seal()
        with self.assertRaisesRegex(ValueError, "duplicate gate result: format"):
            self.verify()

        self.summary.write_text("parity\tPASS\n")
        (self.directory / "parity.json").unlink()
        self.seal()
        with self.assertRaisesRegex(ValueError, "omits the report for parity"):
            self.verify()

        self.summary.write_text("format\tPASS\n")
        (self.directory / "format.log").unlink()
        self.seal()
        with self.assertRaisesRegex(ValueError, "omits the log for format"):
            self.verify()

    def test_manifest_cannot_direct_reads_through_parent_paths_or_symlinks(self):
        self.successful_run()
        log = self.directory / "format.log"
        log.unlink()
        log.symlink_to(self.directory / "lint.log")
        with self.assertRaises(OSError):
            self.verify()
        with self.manifest.open("a") as manifest:
            manifest.write("f" * 64 + "  ./../unrelated\n")
        with self.assertRaisesRegex(ValueError, "invalid checksum record"):
            self.verify()
