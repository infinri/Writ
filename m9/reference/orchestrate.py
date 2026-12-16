"""Schedule one preregistered CC-SEC-01 series on its independently verified host."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import os
import re
import signal
import sys
import tarfile
import time

import reference_host as host

COUNT = 120


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def persist(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receipt(path, obj):
    # Create-only even after a crash. A truncated receipt is never accepted.
    partial = path.with_suffix(".pending")
    with partial.open("x") as out:
        json.dump(obj, out, sort_keys=True)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    os.link(partial, path)
    partial.unlink()
    persist(path.parent)


def utc(value):
    t = datetime.fromisoformat(value)
    require(t.utcoffset() == timezone.utc.utcoffset(t), "UTC timestamp required")
    return t.timestamp()


def inputs(file, expected):
    require(sha(file) == expected, "execution manifest differs from owner record")
    c = load(file)
    series = Path(c["series"])
    require(series.is_absolute() and sha(series/"plan.json") == c["plan"], "wrong series or plan")
    plan = load(series/"plan.json")
    require(len(plan["blocks"]) == COUNT, "wrong series length")
    require(plan["role"] in ("calibration", "known-good", "slowed", "candidate"), "unknown role")
    require(plan["role"] == "candidate" or plan["source"] == "73c2842d9c10051d2c67ef29ef448258a5baafce",
            "wrong reference source")
    for key in ("series", "base", "overlay", "seed_image", "ssh_config", "ac_online", "boost",
                "temperature_millidegrees", "guest_tool", "guest_source", "guest_kernel", "guest_adapter",
                "guest_broker", "guest_series"):
        require(Path(c[key]).is_absolute(), f"absolute {key} path required")
    if plan["role"] == "slowed":
        require(Path(c["guest_slow_kernel"]).is_absolute(), "missing slowed probe")
    for name in ("orchestrate.py", "reference_host.py", "reference_guest.sh"):
        require(c["implementation"][name] == sha(Path(__file__).with_name(name)), "orchestrator changed")
    for key in ("machine_id_sha256", "overlay_sha256", "seed_sha256", "ssh_sha256"):
        require(re.fullmatch("[a-f0-9]{64}", c[key]), f"invalid {key}")
    require(len(c["vcpus"]) == 2 and all(type(cpu) is int and cpu >= 0 for cpu in c["vcpus"])
            and len(set(c["vcpus"])) == 2 and c["host_kernel"], "invalid CPU/kernel profile")
    approvals = c["receipts"]
    keys = ["profile"]
    if plan["role"] != "calibration":
        keys += ["calibration", "margin_review"]
    for key in keys:
        require(sha(Path(approvals[key])) == plan[key], f"changed {key} receipt")
    require(load(Path(approvals["profile"]))["reference_host_verified"] is True, "unverified host")
    if "margin_review" in keys:
        margin = load(Path(approvals["margin_review"]))
        cal = load(Path(approvals["calibration"]))
        require(margin["approved"] is True and margin["calibration"] == plan["calibration"]
                and margin["margin_ns"] == cal["margin_ns"] == plan["margin_ns"]
                and cal["status"] == "calibrated" and cal["profile"] == plan["profile"], "unapproved margin")
    if plan["role"] == "candidate":
        controls = [Path(p) for p in approvals["controls"]]
        require([sha(p) for p in controls] == plan["controls"], "wrong controls")
        reports = [load(p) for p in controls]
        require({r["role"] for r in reports} == {"slowed", "known-good"} and all(
            r["status"] == "control-validated" and all(r[k] == plan[k] for k in
            ("profile", "margin_review", "calibration", "procedure", "config", "margin_ns")) for r in reports),
            "validated controls required")
    windows = [(utc(a), utc(b)) for a, b in c["windows"]]
    require(len(windows) == COUNT and all(a < b for a, b in windows)
            and all(b <= a for (_, b), (a, _) in zip(windows, windows[1:])), "invalid scheduled windows")
    return c, plan, windows


def journal_for(series):
    return series.with_name(series.name + ".orchestration")


def state(series, manifest, verify=True):
    journal = journal_for(series)
    completed = []
    boots = set()
    for n in range(1, COUNT+1):
        slot = journal/f"{n:03}"
        raw = series/f"{n:03}"
        if not (slot/"done.json").exists():
            if slot.exists() or raw.exists() or (series/f"guest-telemetry-{n:03}").exists():
                return completed, "claimed", n
            require(not any((journal/f"{i:03}").exists() or (series/f"{i:03}").exists()
                            for i in range(n+1, COUNT+1)), "orphaned later attempt")
            return completed, "waiting", n
        done = load(slot/"done.json")
        require(done["manifest"] == manifest and done["number"] == n and
                (not verify or (done["block"] == sha(raw/"block.json") and done["telemetry"] == sha(raw/"telemetry.tar")))
                and done["boot"] not in boots, "invalid completion receipt")
        boots.add(done["boot"])
        completed.append(done)
    return completed, "awaiting-independent-review", None


@contextmanager
def writer(journal):
    journal.mkdir(mode=0o700, exist_ok=True)
    persist(journal.parent)
    with (journal/"writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def progress(series, n):
    journal = journal_for(series)
    running = False
    if (journal/"writer.lock").exists():
        with (journal/"writer.lock").open("rb") as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                running = True
    return dict(controller_active=running,
                phase_summaries=len(list((series/f"{n:03}").glob("*/phase.json"))) if n else 0)


def collect(c, plan, n, slot, end, manifest, boots):
    series = Path(c["series"])
    raw = series/f"{n:03}"
    obs = slot/"observations"
    obs.mkdir()
    guest = series/f"guest-telemetry-{n:03}"
    guest.mkdir(mode=0o700)
    receipt(guest/"attempt.json", dict(plan=c["plan"], number=n, manifest=manifest))
    boot = host.collect(c, plan, n, obs, end)
    block = load(raw/"block.json")
    require(block["boot"] == boot and boot not in boots and block["plan"] == c["plan"] and
            block["number"] == n and len(block["phases"]) == len(plan["blocks"][n-1]), "invalid guest block")
    for i, (name, digest) in enumerate(zip(plan["blocks"][n-1], block["phases"], strict=True)):
        phase = raw/str(i)/"phase.json"
        require(sha(phase) == digest and load(phase)["name"] == name, "phase evidence changed")
    archive = raw/"telemetry.tar"
    with tarfile.open(archive, "x:") as out:
        out.add(obs, arcname="host")
        out.add(series/f"guest-telemetry-{n:03}", arcname="guest")
    for tree in (raw, obs):
        for directory, _, files in os.walk(tree, topdown=False):
            for file in files:
                persist(Path(directory)/file)
            persist(Path(directory))
    receipt(slot/"done.json", dict(manifest=manifest, number=n, boot=boot,
                                  block=sha(raw/"block.json"), telemetry=sha(archive)))


def run(c, plan, windows, manifest, paused, now=time.time, sleep=time.sleep):
    series = Path(c["series"])
    journal = journal_for(series)
    with writer(journal), Path(c["overlay"]).open("rb") as reservation:
        fcntl.flock(reservation, fcntl.LOCK_EX | fcntl.LOCK_NB)
        done, status, n = state(series, manifest)
        require(status != "claimed", f"block {n} already claimed; series held")
        if n is None:
            return
        boots = {r["boot"] for r in done}
        frozen_files = None
        for i in range(n, COUNT+1):
            start, end = windows[i-1]
            print(f"Waiting for block {i}/{COUNT} at {c['windows'][i-1][0]}", flush=True)
            while not paused() and now() < start:
                sleep(min(1, max(0, start-now())))
            if paused():
                return
            slot = journal/f"{i:03}"
            slot.mkdir(mode=0o700)
            persist(journal)
            try:
                receipt(slot/"claim.json", dict(manifest=manifest, number=i, utc=now()))
                require(start <= now() < end, "operating period missed")
                if frozen_files is None:
                    host.check_inputs(c)
                    frozen_files = host.file_identities(c)
                require(host.file_identities(c) == frozen_files, "registered VM or SSH inputs changed")
                require(not (series/f"{i:03}").exists(), "guest attempt already exists")
                print(f"Collecting block {i}/{COUNT}", flush=True)
                collect(c, plan, i, slot, end, manifest, boots)
                boots.add(load(slot/"done.json")["boot"])
                print(f"Completed block {i}/{COUNT}", flush=True)
            except BaseException as error:
                receipt(slot/"error.json", dict(error=str(error), utc=now()))
                raise
    print("Collection complete. Independent telemetry review required.", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:2] == ["calendar"]:
        p.add_argument("action")
        p.add_argument("first", help="UTC ISO-8601 first start")
        p.add_argument("interval", type=int, help="seconds between starts")
        p.add_argument("duration", type=int, help="operating window in seconds")
        args = p.parse_args()
        start = datetime.fromtimestamp(utc(args.first), timezone.utc)
        require(0 < args.duration <= args.interval, "overlapping or empty windows")
        starts = [start + timedelta(seconds=i*args.interval) for i in range(COUNT)]
        print(json.dumps([[s.isoformat(), (s+timedelta(seconds=args.duration)).isoformat()] for s in starts]))
        return
    p.add_argument("action", choices=("check", "run", "status", "inventory"))
    p.add_argument("manifest", type=Path)
    p.add_argument("sha256", help="independently registered manifest digest")
    args = p.parse_args()
    c, plan, windows = inputs(args.manifest, args.sha256)
    if args.action != "run":
        done, status, n = state(Path(c["series"]), args.sha256, verify=args.action != "status")
        result = dict(role=plan["role"], completed=len(done), state=status, block=n)
        result.update(progress(Path(c["series"]), n))
        if args.action == "inventory":
            require(n is None, "series incomplete")
            result.update(plan=c["plan"], manifest=args.sha256, block_sha256=[r["block"] for r in done],
                          telemetry_sha256=[r["telemetry"] for r in done])
        print(json.dumps(result))
        return
    stopping = False

    def pause(signum, frame):
        nonlocal stopping
        stopping = True
        print("Pause requested. Draining any claimed block.", file=sys.stderr, flush=True)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, pause)
    run(c, plan, windows, args.sha256, lambda: stopping)


if __name__ == "__main__":
    main()
