"""Use the PR #23 timing samples to exercise the driver's actual verdict and report."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import check_control_independence as driver


class ControlIndependencePolicyTests(unittest.TestCase):
    samples = {
        "idle": [2523, 2524, 2524, 2544, 2664],
        "stopped": [2654, 2534, 2604, 2584, 3956],
        "crashed": [2524, 2564, 2544, 3936, 2544],
        "loaded": [3895, 4026, 4377, 3996, 4016],
    }

    def run_driver(self, *, experimental=False, mismatch=None, at_ceiling=False, error=None):
        def phase(name, *_args):
            if error and name == "loaded":
                raise error
            result = dict(decisions="same", fixed_order_broker_outputs="same", kernel_parity="same",
                          p95_ns=self.samples[name])
            if name == "loaded":
                if mismatch:
                    result[mismatch] = "different"
                if at_ceiling:
                    result["p95_ns"] = [2664] * 5
            return result

        with tempfile.TemporaryDirectory() as work:
            summary = Path(work) / "summary"
            argv = ["driver", "--kernel", sys.executable, "--adapter", sys.executable,
                    "--broker", sys.executable, "--evidence", str(Path(work) / "evidence")]
            if experimental:
                argv.append("--experimental-main")
            out, err = StringIO(), StringIO()
            with (patch.object(sys, "argv", argv), patch.object(driver, "phase", side_effect=phase),
                  patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary)),
                  redirect_stdout(out), redirect_stderr(err)):
                status = driver.main()
            return status, json.loads(out.getvalue()), err.getvalue(), summary.read_text() if summary.exists() else ""

    def test_latency_miss_retains_failed_verdict_in_both_modes(self):
        strict, strict_report, _, _ = self.run_driver()
        status, report, log, summary = self.run_driver(experimental=True)
        self.assertEqual((strict, status), (3, 0))
        self.assertEqual(strict_report, report)
        self.assertTrue(report["equivalent"])
        self.assertFalse(report["cc_sec_01"])
        self.assertFalse(report["latency_within_baseline"])
        self.assertEqual(report["phases"]["loaded"]["p95_ns"], self.samples["loaded"])
        self.assertIn("::warning::", log)
        self.assertIn("Idle ceiling 2664 ns", summary)
        self.assertIn("loaded 4016 ns", summary)

    def test_functional_failures_remain_blocking_even_with_latency_miss(self):
        for field in ("decisions", "fixed_order_broker_outputs", "kernel_parity"):
            with self.subTest(field=field):
                status, report, _, _ = self.run_driver(experimental=True, mismatch=field)
                self.assertEqual(status, 1)
                self.assertFalse(report["equivalent"])

    def test_exact_ceiling_passes_under_strict_policy(self):
        status, report, _, _ = self.run_driver(at_ceiling=True)
        self.assertEqual(status, 0)
        self.assertTrue(report["cc_sec_01"])

    def test_incomplete_phase_still_fails(self):
        with self.assertRaisesRegex(RuntimeError, "incomplete measurement"):
            self.run_driver(experimental=True, error=RuntimeError("incomplete measurement"))
