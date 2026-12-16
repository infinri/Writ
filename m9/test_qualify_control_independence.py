"""Offline tests. No CI or reference workload is executed."""
from contextlib import redirect_stdout
from fractions import Fraction
import io
import json
from math import comb
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import check_control_independence as original
import qualify_control_independence as q


def sample(name, elapsed):
    return {"name": name, "result": {**dict.fromkeys(q.FUNCTIONAL, "a"*64),
            "help_requests": [1, 2, 3] if name == "loaded" else [],
            "p95_ns": [elapsed+1, elapsed, elapsed, elapsed+2, elapsed]}}


def series(role, deltas, margin=0):
    plan = dict(role=role, blocks=q.schedule(role, 4361), margin_ns=margin)
    blocks = []
    for i, names in enumerate(plan["blocks"]):
        block = []
        for j, name in enumerate(names):
            offset = deltas[i] if name == "loaded" or (role == "calibration" and j == 1) else 0
            block.append(sample(name, 200 + offset))
        blocks.append(block)
    return plan, blocks


class Decisions(unittest.TestCase):
    def test_calibration_absolute_rank_and_ties(self):
        plan, blocks = series("calibration", list(range(-119, 1)))
        self.assertEqual(q.summarize(plan, blocks)["margin_ns"], 47)
        self.assertEqual(q.summarize(*series("calibration", [0]*120))["margin_ns"], 0)

    def test_upper_bound_at_exact_fit_count(self):
        for fit, status in ((72, "timing-blocked"), (73, "timing-qualified")):
            r = q.summarize(*series("candidate", [3]*fit + [4]*(120-fit), margin=3))
            self.assertEqual((r["status"], r["fit_counts"]["loaded"]), (status, fit))
            self.assertEqual(r["upper_ns"]["loaded"], 3 if fit == 73 else 4)
        self.assertEqual(q.summarize(*series("candidate", [-1]*120))["upper_ns"]["loaded"], -1)

    def test_validation_controls(self):
        for role, delta, status in (("known-good", 0, "control-validated"),
                                    ("slowed", 0, "control-blocked"),
                                    ("known-good", 1, "control-blocked"),
                                    ("slowed", 1, "control-validated")):
            self.assertEqual(q.summarize(*series(role, [delta]*120))["status"], status)

    def test_schedule_and_invalid_evidence(self):
        plan, blocks = series("candidate", [0]*120)
        self.assertEqual(plan["blocks"], q.schedule("candidate", 4361))
        self.assertEqual(len(set(map(tuple, plan["blocks"]))), 12)
        for names in plan["blocks"]:
            self.assertEqual(sorted(names), sorted(["idle"]*3 + list(q.CONDITIONS)))
            self.assertTrue(all(names[i:i+2].count("idle") == 1 for i in (0, 2, 4)))
        with self.assertRaises(ValueError):
            q.summarize(plan, blocks[:-1])
        for key, value in (("decisions", "b"*64), ("kernel_parity", ""), ("fixed_order_broker_outputs", "z"),
                           ("p95_ns", [0]*4), ("help_requests", [0])):
            with self.subTest(key=key), patch.dict(blocks[-1][-1]["result"], {key: value}):
                with self.assertRaises(ValueError):
                    q.summarize(plan, blocks)
        blocks[0].reverse()
        with self.assertRaises(ValueError):
            q.summarize(plan, blocks)

    def test_historical_rules(self):
        for ceiling, loaded, expected in ((7932, 7431, 0), (4847, 7712, 3)):
            def phase(name, *unused):
                return sample(name, loaded if name == "loaded" else ceiling)["result"] | {
                    "p95_ns": [loaded]*5 if name == "loaded" else [ceiling]*5}
            with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "argv", [
                    "test", "--evidence", tmp + "/out", "--kernel", "k", "--adapter", "a", "--broker", "b"
            ]), patch.object(original, "phase", side_effect=phase), patch.object(
                    original.parity, "executable_digest", return_value="synthetic"), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(original.main(), expected)
                self.assertEqual(json.loads(out.getvalue())["idle_p95_upper_ns"], ceiling)


class IndependentStatistics(unittest.TestCase):
    def test_ranks_and_power(self):
        # Derive the ranks from the allocation without using either implementation index.
        cdf = Fraction()
        for k in range(121):
            next_cdf = cdf + Fraction(comb(120, k), 2**120)
            if next_cdf > Fraction(1, 80):
                break
            cdf = next_cdf
        self.assertEqual((k, 121-k), (48, 73))
        self.assertAlmostEqual(float(cdf), .01104136, places=8)
        def tail(rank):
            return sum(Fraction(comb(120, j)*7**j*3**(120-j), 10**120) for j in range(rank, 121))
        self.assertAlmostEqual(float(tail(93)), .04247972, places=8)
        self.assertAlmostEqual(float(1-3*(1-tail(73))), .96280427, places=8)

    def test_independent_calibration_by_rank_interleavings(self):
        # Interleave 120 continuous future magnitudes with 120 calibration magnitudes.
        # If j precede calibration rank 48, j fit either sign; remaining signs are fair coins.
        for target, expected in ((73, .97444646), (93, .06008495)):
            probability = Fraction()
            for j in range(121):
                ways = comb(47+j, 47)*comb(192-j, 72)
                signs = sum(comb(120-j, i) for i in range(max(0, target-j), 121-j))
                probability += Fraction(ways*signs, comb(240, 120)*2**(120-j))
            self.assertAlmostEqual(float(probability), expected, places=8)


class Evidence(unittest.TestCase):
    def test_plan_dependencies_and_block_entry(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(q, "source_identity", return_value=q.REFERENCE):
            root = Path(tmp)
            args = SimpleNamespace(role="calibration", series=root/"series", source=original.ROOT,
                                   profile=root/"profile", seed=72, kernel=root/"kernel",
                                   adapter=root/"adapter", broker=root/"broker", slow_kernel=root/"slow",
                                   calibration=root/"calibration", margin_review=root/"margin", controls=[])
            for key in ("kernel", "adapter", "broker", "slow_kernel"):
                getattr(args, key).write_text(key)
            q.save(args.profile, {"reference_host_verified": False})
            with self.assertRaisesRegex(ValueError, "host verification"):
                q.make_plan(args)
            args.profile.unlink()
            q.save(args.profile, {"reference_host_verified": True})
            q.make_plan(args)
            args.plan_sha256 = q.digest(args.series/"plan.json")
            args.number = 1
            def fake_phase(name, config, tls, commands, golden, step):
                self.assertEqual(commands.kernel, args.kernel)
                return sample(name, 100)["result"]
            with patch.object(q.os, "sched_getaffinity", return_value={0, 1}), patch.object(
                    q.time, "sleep"), patch.object(original, "phase", side_effect=fake_phase):
                q.run_block(args)
                with self.assertRaises(FileExistsError):
                    q.run_block(args)
                args.number = 2
                with self.assertRaisesRegex(ValueError, "fresh guest boot"):
                    q.run_block(args)
            plan = q.read(args.series/"plan.json")
            q.save(args.calibration, q.summarize(plan, series("calibration", [0]*120)[1]))
            q.save(args.margin_review, dict(approved=True, calibration=q.digest(args.calibration), margin_ns=1))
            args.role, args.series = "known-good", root/"known-good"
            with self.assertRaisesRegex(ValueError, "margin approval"):
                q.make_plan(args)
            args.margin_review.unlink()
            q.save(args.margin_review, dict(approved=True, calibration=q.digest(args.calibration), margin_ns=0))
            for role, delta in (("known-good", 0), ("slowed", 1)):
                args.role, args.series = role, root/role
                q.make_plan(args)
                plan = q.read(args.series/"plan.json")
                blocks = [[sample(name, 100 + (delta if name == "loaded" else 0))
                           for name in names] for names in plan["blocks"]]
                path = root/(role+".json")
                q.save(path, q.summarize(plan, blocks))
                args.controls.append(path)
            args.role, args.series = "candidate", root/"candidate"
            with patch.object(args, "controls", [args.controls[0]]*2), self.assertRaisesRegex(ValueError, "distinct"):
                q.make_plan(args)
            q.make_plan(args)
            self.assertEqual(len(q.read(args.series/"plan.json")["controls"]), 2)

    def test_slow_source_only_extends_the_timed_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(source=original.ROOT, calibration=root/"cal", output=root/"slow.rs")
            q.save(args.calibration, dict(source=q.REFERENCE, status="calibrated", margin_ns=11))
            q.slow_source(args)
            source = args.output.read_text()
            start = source.index("            let delay_start")
            end = source.index("            let elapsed", start)
            self.assertLess(source.index("let decision = black_box"), start)
            self.assertIn("< 23_u128", source[start:end])
            normal = (args.source/"kernel/examples/control_independence.rs").read_text()
            self.assertEqual(source[:start] + source[end:], normal)

    def test_reviewed_series_round_trip_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan, blocks = series("candidate", [1]*120)
            plan.update(procedure=q.digest(Path(q.__file__)),
                        config=q.digest(Path(q.__file__).with_name("control_independence_config.py")))
            q.save(root/"plan.json", plan)
            sha = q.digest(root/"plan.json")
            hashes = []
            telemetry = []
            for i, observations in enumerate(blocks, 1):
                directory = root/f"{i:03}"
                directory.mkdir()
                (directory/"telemetry.tar").write_bytes(b"synthetic telemetry")
                telemetry.append(q.digest(directory/"telemetry.tar"))
                phases = []
                for j, observation in enumerate(observations):
                    step = directory/str(j)
                    step.mkdir()
                    q.save(step/"phase.json", observation)
                    phases.append(q.digest(step/"phase.json"))
                q.save(directory/"block.json", dict(boot=str(i), plan=sha, number=i, phases=phases))
                hashes.append(q.digest(directory/"block.json"))
            args = SimpleNamespace(series=root, plan_sha256=sha, review=root/"review", output=root/"report")
            q.save(args.review, dict(valid=True, plan=sha, block_sha256=hashes, telemetry_sha256=telemetry))
            self.assertEqual(q.analyze(args), 1)
            self.assertEqual(q.read(args.output)["status"], "timing-blocked")
            (root/"120/0/phase.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "phase evidence changed"):
                q.analyze(args)


if __name__ == "__main__":
    unittest.main()
