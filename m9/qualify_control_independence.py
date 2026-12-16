"""Offline CC-SEC-01 reference qualification. No command activates a release gate."""
import argparse
from datetime import datetime, timezone
import hashlib
import itertools
import json
import os
from pathlib import Path
import random
import re
from statistics import median
import subprocess
import sys
import time
from types import SimpleNamespace

from control_independence_config import gateway_config

REFERENCE = "73c2842d9c10051d2c67ef29ef448258a5baafce"
BLOCKS = 120
CONDITIONS = ("stopped", "crashed", "loaded")
FUNCTIONAL = ("decisions", "kernel_parity", "fixed_order_broker_outputs")
ROLES = ("calibration", "known-good", "slowed", "candidate")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def save(path, data):
    with path.open("x") as out:
        json.dump(data, out, indent=2)
        out.write("\n")


def schedule(role, seed):
    rng = random.Random(seed)
    orders = list(itertools.permutations(CONDITIONS))
    blocks = []
    for _ in range(BLOCKS):
        if role == "calibration":
            blocks.append(["idle", "idle"])
            continue
        names = []
        idle_first = rng.choice((True, False))
        for name in rng.choice(orders):
            names.extend(("idle", name) if idle_first else (name, "idle"))
            idle_first = not idle_first
        blocks.append(names)
    return blocks


def source_identity(path):
    def git(*args):
        return subprocess.check_output(["git", "-C", path, *args], text=True).strip()
    require(not git("status", "--porcelain", "--untracked-files=all"), "dirty measurement source")
    return git("rev-parse", "HEAD")


def make_plan(args):
    source = source_identity(args.source)
    require(args.role == "candidate" or source == REFERENCE, "wrong reference build")
    require(read(args.profile)["reference_host_verified"] is True, "reference host verification required")
    profile = digest(args.profile)
    hashes = {key: digest(getattr(args, key)) for key in ("kernel", "adapter", "broker")}
    plan = dict(version=1, role=args.role, source=source, executables=hashes,
                profile=profile, seed=args.seed, blocks=schedule(args.role, args.seed),
                procedure=digest(Path(__file__)), config=digest(Path(__file__).with_name("control_independence_config.py")))
    if args.role != "calibration":
        require(args.calibration and args.margin_review, "supply calibration report and signed margin review")
        cal = read(args.calibration)
        require(cal["status"] == "calibrated" and cal["profile"] == profile
                and all(cal[k] == plan[k] for k in ("version", "procedure", "config"))
                and cal["source"] == REFERENCE, "wrong calibration")
        approval = read(args.margin_review)
        require(approval["approved"] is True and approval["calibration"] == digest(args.calibration)
                and approval["margin_ns"] == cal["margin_ns"] and type(cal["margin_ns"]) is int
                and cal["margin_ns"] >= 0, "margin approval does not match calibration")
        if args.role != "candidate":
            require(cal["executables"] == hashes, "reference binaries differ from calibration")
        plan.update(margin_ns=cal["margin_ns"], calibration=digest(args.calibration),
                    margin_review=digest(args.margin_review))
    if args.role == "slowed":
        require(args.slow_kernel, "missing slowed probe")
        plan["slow_kernel"] = digest(args.slow_kernel)
        require(plan["slow_kernel"] != hashes["kernel"], "slowed control uses ordinary binary")
    if args.role == "candidate":
        require(args.controls and len(args.controls) == 2, "both control reports required")
        roles = set()
        for path in args.controls:
            control = read(path)
            require(control["status"] == "control-validated" and
                    all(control[k] == plan[k] for k in ("calibration", "margin_review", "profile",
                                                        "procedure", "config", "margin_ns")),
                    "control failed or belongs to a different series")
            roles.add(control["role"])
        require(roles == {"known-good", "slowed"}, "both distinct controls required")
        plan["controls"] = [digest(path) for path in args.controls]
    args.series.mkdir(mode=0o700)
    save(args.series / "plan.json", plan)


def checked_plan(args):
    path = args.series / "plan.json"
    require(digest(path) == args.plan_sha256, "plan digest differs from preregistration")
    plan = read(path)
    require(plan["procedure"] == digest(Path(__file__)) and
            plan["config"] == digest(Path(__file__).with_name("control_independence_config.py")),
            "procedure differs from preregistration")
    return plan


def phase_values(data, name):
    identity = tuple(data[k] for k in FUNCTIONAL)
    require(all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in identity),
            "missing functional digest")
    samples = data["p95_ns"]
    require(len(samples) == 5 and all(type(v) is int and v >= 0 for v in samples), "invalid p95s")
    requests = data["help_requests"]
    require(len(requests) == (3 if name == "loaded" else 0)
            and all(type(v) is int and v > 0 for v in requests), "invalid gateway load")
    return identity, median(samples)


def run_block(args):
    plan = checked_plan(args)
    number = args.number
    require(1 <= number <= BLOCKS, "invalid block number")
    if number > 1:
        require((args.series / f"{number-1:03}/block.json").is_file(), "previous block incomplete")
    out = args.series / f"{number:03}"
    out.mkdir(mode=0o700)  # Persistent attempt marker, including partial or failed blocks.
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    require(os.sched_getaffinity(0) == {0, 1}, "wrong guest CPU mask")
    for previous in args.series.glob("*/block.json"):
        require(read(previous)["boot"] != boot, "fresh guest boot required")
    source = args.source.resolve()
    require(source_identity(source) == plan["source"], "source changed")
    for key, expected in plan["executables"].items():
        require(digest(getattr(args, key)) == expected, f"{key} changed")
    if plan["role"] == "slowed":
        require(args.slow_kernel and digest(args.slow_kernel) == plan["slow_kernel"], "slowed probe changed")
    # Load the original functional oracle, fixtures and gateway from the measured checkout.
    sys.path.insert(0, str(source / "m9"))
    import check_control_independence as driver
    require(driver.ROOT == source, "wrong phase driver")
    golden = driver.parity.load_cases(source / "m1/fixtures/sets/golden-decisions.jsonl")
    record = dict(number=number, plan=args.plan_sha256, boot=boot, phases=[],
                  utc=datetime.now(timezone.utc).isoformat())
    time.sleep(10)
    expected_identity = None
    if number > 1:
        baseline = read(args.series / "001/0/phase.json")
        expected_identity, _ = phase_values(baseline["result"], baseline["name"])
    for index, name in enumerate(plan["blocks"][number-1]):
        step = out / str(index)
        step.mkdir()
        kernel = args.slow_kernel if name == "loaded" and plan["role"] == "slowed" else args.kernel
        commands = SimpleNamespace(kernel=kernel.resolve(), adapter=args.adapter.resolve(), broker=args.broker.resolve())
        with gateway_config(source) as (config, tls):
            start = time.monotonic_ns()
            result = driver.phase(name, config, tls, commands, golden, step)
            end = time.monotonic_ns()
        info = dict(name=name, start_ns=start, end_ns=end, result=result)
        save(step / "phase.json", info)
        identity, _ = phase_values(result, name)
        require(expected_identity in (None, identity), "functional mismatch")
        expected_identity = identity
        record["phases"].append(digest(step / "phase.json"))
    save(out / "block.json", record)


def summarize(plan, blocks):
    differences = {k: [] for k in (("idle",) if plan["role"] == "calibration" else CONDITIONS)}
    require(len(blocks) == BLOCKS, "incomplete series")
    expected_identity = None
    for names, observations in zip(plan["blocks"], blocks, strict=True):
        times = []
        for name, observation in zip(names, observations, strict=True):
            require(name == observation["name"], "phase differs from schedule")
            identity, elapsed = phase_values(observation["result"], name)
            require(expected_identity in (None, identity), "functional mismatch in series")
            expected_identity = identity
            times.append(elapsed)
        for i in range(0, len(names), 2):
            first, second = names[i:i+2]
            delta = times[i+1] - times[i]
            if first == second == "idle":
                differences["idle"].append(abs(delta))
            elif first == "idle":
                differences[second].append(delta)
            else:
                require(second == "idle", "unpaired condition")
                differences[first].append(-delta)
    report = {k: v for k, v in plan.items() if k != "blocks"}
    report["differences_ns"] = differences
    if plan["role"] == "calibration":
        report.update(status="calibrated", margin_ns=sorted(differences["idle"])[47])
    else:
        upper = {k: sorted(v)[72] for k, v in differences.items()}
        margin = plan["margin_ns"]
        fits = {k: sum(x <= margin for x in v) for k, v in differences.items()}
        misses = {k for k, u in upper.items() if u > margin}
        if plan["role"] == "candidate":
            status = "timing-qualified" if not misses else "timing-blocked"
        else:
            valid = "loaded" in misses if plan["role"] == "slowed" else not misses
            status = "control-validated" if valid else "control-blocked"
        report.update(status=status, upper_ns=upper, fit_counts=fits)
    return report


def analyze(args):
    plan = checked_plan(args)
    review = read(args.review)
    require(review["plan"] == args.plan_sha256 and review["valid"] is True, "missing valid telemetry review")
    blocks = []
    boots = set()
    for number in range(1, BLOCKS+1):
        root = args.series / f"{number:03}"
        entry = root / "block.json"
        block = read(entry)
        require(block["number"] == number and block["plan"] == args.plan_sha256 and
                block["boot"] not in boots, "wrong or duplicate block")
        boots.add(block["boot"])
        require(digest(entry) == review["block_sha256"][number-1], "unreviewed block")
        require(digest(root / "telemetry.tar") == review["telemetry_sha256"][number-1],
                "telemetry archive differs from review")
        phases = []
        for i, expected in enumerate(block["phases"]):
            path = root / str(i) / "phase.json"
            require(digest(path) == expected, "phase evidence changed")
            phases.append(read(path))
        blocks.append(phases)
    require(len(review["block_sha256"]) == len(review["telemetry_sha256"]) == BLOCKS,
            "review must bind exactly 120 blocks and telemetry archives")
    report = summarize(plan, blocks)
    report.update(plan=args.plan_sha256, telemetry_review=digest(args.review))
    save(args.output, report)
    return int(report["status"].endswith("blocked"))


def slow_source(args):
    cal = read(args.calibration)
    require(cal["status"] == "calibrated" and cal["source"] == REFERENCE, "expected reference calibration")
    delay = 2 * cal["margin_ns"] + 1
    require(0 < delay < 2**64, "delay out of range")
    original = (args.source / "kernel/examples/control_independence.rs").read_text()
    marker = "            let elapsed = start.elapsed().as_nanos();"
    require(original.count(marker) == 1, "unexpected probe timing boundary")
    wait = (f"            let delay_start = Instant::now();\n"
            f"            while delay_start.elapsed().as_nanos() < {delay}_u128 {{\n"
            "                std::hint::spin_loop();\n            }\n")
    with args.output.open("x") as out:
        out.write(original.replace(marker, wait + marker))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--role", choices=ROLES, required=True)
    plan.add_argument("--seed", type=int, required=True)
    plan.add_argument("--profile", type=Path, required=True)
    plan.add_argument("--margin-review", type=Path)
    plan.add_argument("--calibration", type=Path)
    plan.add_argument("--controls", type=Path, nargs=2)
    block = sub.add_parser("block")
    block.add_argument("--number", required=True, type=int)
    analysis = sub.add_parser("analyze")
    analysis.add_argument("--review", required=True, type=Path)
    slow = sub.add_parser("slow-source")
    slow.add_argument("--calibration", type=Path, required=True)
    for cmd in (plan, block, slow):
        cmd.add_argument("--source", type=Path, required=True)
    for cmd in (plan, block):
        for key in ("kernel", "adapter", "broker", "slow-kernel"):
            cmd.add_argument("--" + key, type=Path, required=key != "slow-kernel")
    for cmd in (block, analysis):
        cmd.add_argument("--plan-sha256", required=True)
    for cmd in (plan, block, analysis):
        cmd.add_argument("--series", required=True, type=Path)
    for cmd in (analysis, slow):
        cmd.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    return {"plan": make_plan, "block": run_block, "analyze": analyze,
            "slow-source": slow_source}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
