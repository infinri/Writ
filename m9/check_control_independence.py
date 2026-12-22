"""Exercise CC-SEC-01 against a private loopback gateway and the real kernel and broker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import http.client
import json
import multiprocessing
import os
from pathlib import Path
import platform
import signal
import ssl
import statistics
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

import browser_management

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "m1/driver"))
import parity


def serve(config, ready, stopping):
    with browser_management.server(config) as gateway:
        ready.send(gateway.server_port)
        ready.close()
        gateway.timeout = 0.1
        while not stopping.is_set():
            gateway.handle_request()


def read_help(port, tls):
    with closing(http.client.HTTPSConnection("127.0.0.1", port, context=tls, timeout=5)) as connection:
        connection.request("GET", "/management-help.html")
        response = connection.getresponse()
        if response.status != 200 or not response.read():
            raise RuntimeError("gateway did not serve the shipped help page")


def read_until_stopped(port, tls, stop, ready):
    completed = 0
    while not stop.is_set():
        read_help(port, tls)
        completed += 1
        ready.set()
    return completed


def measure_kernel(command, golden):
    lines = subprocess.check_output([command], text=True, timeout=30).splitlines()
    if len(lines) != len(golden) + 1:
        raise ValueError("incomplete kernel result")
    for case, line in zip(golden, lines):
        if differences := parity.compare(case, json.loads(line)):
            raise ValueError((case["id"], differences))
    digest = hashlib.sha256("\n".join(lines[:-1]).encode()).hexdigest()
    return digest, int(lines[-1])


def kernel_parity(adapter, evidence):
    fixtures = ROOT / "m1/fixtures"
    manifest = json.loads((fixtures / "manifest.json").read_text())
    digest = hashlib.sha256()
    for spec in manifest["sets"]:
        if spec["command"] not in {"canonical", "decide", "check-acceptance", "external-refusal"}:
            continue
        cases = parity.load_cases(fixtures / spec["file"])
        result = parity.invoke([str(adapter)], spec["command"], parity.request_lines(cases), 30)
        (evidence / (spec["name"] + ".jsonl")).write_bytes(result["stdout"])
        outputs, errors = parity.parse_responses(result["stdout"], [case["id"] for case in cases])
        if result["error"] or errors or any(parity.compare(case, outputs[case["id"]]) for case in cases):
            raise ValueError(f"kernel parity failed for {spec['name']}")
        digest.update(result["stdout"])
    return digest.hexdigest()


def broker_comparison(adapter, closure, evidence):
    # The original SC-64 oracle accepts either serialization of two racing
    # operations. Exercise both orders with identical inputs in every phase.
    case_id = "sc-64-concurrent-invalidation-and-publication"
    fixtures = ROOT / "m1/fixtures/sets/transition-scenarios.jsonl"
    case = next(c for c in parity.load_cases(fixtures) if c["id"] == case_id)
    raw = json.loads(closure.read_bytes())
    observed = raw["outputs"]["transition-scenarios"].pop(case_id)
    alternatives = case["expect"]["one_of"]
    if observed not in alternatives or len(alternatives) != 2:
        raise ValueError("SC-64 race did not match the frozen oracle")
    operations = case["input"]["steps"][0]["operations"]
    if [op["op"] for op in operations] != ["update_artifact", "effect"]:
        raise ValueError("unexpected SC-64 operations")
    serial = {}
    for index, order in enumerate(((0, 1), (1, 0))):
        name = "-then-".join(operations[n]["op"] for n in order)
        request = {"id": case_id, "input": case["input"] | {"steps": [operations[n] for n in order]}}
        result = parity.invoke([str(adapter)], "transition-scenario", parity.request_lines([request]), 30)
        (evidence / (name + ".jsonl")).write_bytes(result["stdout"])
        outputs, errors = parity.parse_responses(result["stdout"], [case_id])
        # Only the oracle's concurrent-step wrapper is projected into serial
        # order. Compare the entire actual response, including final receipts.
        oracle = alternatives[index]
        expected = oracle | {"steps": [oracle["steps"][0]["results"][n] for n in order]}
        if result["error"] or errors or outputs[case_id] != expected:
            raise ValueError(f"SC-64 {name} differed from its complete frozen outcome")
        serial[name] = outputs[case_id]
    raw["controlled_sc64"] = serial
    comparable = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()
    return comparable, alternatives.index(observed)


def phase(name, config, tls, args, golden, evidence):
    evidence = evidence / name
    evidence.mkdir(mode=0o700)
    receive, send = multiprocessing.Pipe(duplex=False)
    stopping = multiprocessing.Event()
    gateway = multiprocessing.Process(target=serve, args=(config, send, stopping))
    gateway.start()
    send.close()
    stop = threading.Event()
    output = evidence / "broker-output.json"
    broker = None
    try:
        if not receive.poll(10):
            raise RuntimeError("gateway startup timed out")
        port = receive.recv()
        read_help(port, tls)
        with ThreadPoolExecutor(max_workers=3) as pool:
            clients = []
            try:
                if name == "loaded":
                    # Three ordinary, simultaneous readers for the one request handler.
                    events = [threading.Event() for _ in range(3)]
                    clients = [pool.submit(read_until_stopped, port, tls, stop, event) for event in events]
                    if not all(event.wait(10) for event in events):
                        raise RuntimeError("gateway readers did not start")
                broker = subprocess.Popen([
                    sys.executable, str(ROOT / "m3/closure/check.py"), "--proto", str(args.broker),
                    "--repeat", "1", "--dump-outputs", str(output), "--report", str(evidence/"closure.json")
                ], stdout=subprocess.DEVNULL)
                # Exercise the live kernel while the broker starts, before the gateway transition.
                measure_kernel(args.kernel, golden)
                if broker.poll() is not None:
                    raise RuntimeError("broker suite ended before gateway transition")
                if name in {"stopped", "crashed"}:
                    if name == "stopped":
                        stopping.set()
                        expected = 0
                    else:
                        gateway.kill()
                        expected = -signal.SIGKILL
                    gateway.join(5)
                    if gateway.exitcode != expected:
                        raise RuntimeError(f"gateway exit {gateway.exitcode}, expected {expected}")
                full_parity = kernel_parity(args.adapter, evidence)
                results = [measure_kernel(args.kernel, golden) for _ in range(5)]
                if broker.wait(timeout=240) != 0:
                    raise RuntimeError("frozen broker closure gate failed")
                fixed_order, race = broker_comparison(args.broker, output, evidence)
            finally:
                stop.set()
            requests = [client.result() for client in clients]
        with output.open("rb") as stream:
            broker_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        decisions = {digest for digest, _ in results}
        if len(decisions) != 1:
            raise ValueError("kernel outputs differed within phase")
        return {"decisions": decisions.pop(), "broker_outputs": broker_digest, "kernel_parity": full_parity,
                "fixed_order_broker_outputs": fixed_order, "observed_sc64_oracle_index": race,
                "p95_ns": [elapsed for _, elapsed in results], "help_requests": requests}
    finally:
        receive.close()
        if broker is not None and broker.poll() is None:
            broker.kill()
            broker.wait()
        if gateway.is_alive():
            gateway.terminate()
            gateway.join(5)
        if gateway.is_alive():
            gateway.kill()
        gateway.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True, help="release control_independence example")
    parser.add_argument("--adapter", type=Path, required=True, help="m1_line_adapter from the same checkout")
    parser.add_argument("--broker", type=Path, required=True, help="m3_line_adapter from the same checkout")
    parser.add_argument("--evidence", type=Path, help="new directory for raw per-condition results")
    parser.add_argument("--experimental-main", action="store_true",
                        help="report a measured latency miss without blocking experimental main development")
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(mode=0o700)
        evidence = args.evidence
    else:
        evidence = Path(tempfile.mkdtemp(prefix="writ-cc-sec-01-"))
    print(f"CC-SEC-01 raw evidence: {evidence}", file=sys.stderr)
    golden = parity.load_cases(ROOT / "m1/fixtures/sets/golden-decisions.jsonl")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = SimpleNamespace(port=0, cert=root/"cert", key=root/"key", issuer="cc-sec-01",
                                 generation="trial", identity_db=root/"identity", issuer_db=root/"issuer",
                                 management_db=root/"management", management=root/"unused",
                                 credentials=root, assets=ROOT/"m9/ui_assets")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-out", config.cert, "-keyout", config.key],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        tls = ssl.create_default_context(cafile=config.cert)
        phases = {name: phase(name, config, tls, args, golden, evidence)
                  for name in ("idle", "stopped", "crashed", "loaded")}
    idle = phases["idle"]
    # An improvement is allowed. The observed worst idle p95 bounds the median of
    # the five repeated p95 values under each condition; retain all raw samples.
    ceiling = max(idle["p95_ns"])
    equivalent = all(result["decisions"] == idle["decisions"]
             and result["fixed_order_broker_outputs"] == idle["fixed_order_broker_outputs"]
             and result["kernel_parity"] == idle["kernel_parity"] for result in phases.values())
    latency_ok = all(statistics.median(result["p95_ns"]) <= ceiling for result in phases.values())
    print(json.dumps({"cc_sec_01": equivalent and latency_ok, "equivalent": equivalent,
                      "latency_within_baseline": latency_ok, "source": parity.git_head(ROOT),
                      "executables": {name: parity.executable_digest(str(getattr(args, name)))
                                      for name in ("kernel", "adapter", "broker")},
                      "platform": platform.platform(), "cpu_affinity": sorted(os.sched_getaffinity(0)),
                      "phases": phases,
                      "idle_p95_upper_ns": ceiling}, indent=2))
    if args.experimental_main and equivalent and not latency_ok:
        medians = ", ".join(f"{name} {statistics.median(result['p95_ns'])} ns"
                            for name, result in phases.items())
        message = (f"CC-SEC-01 latency FAILED. Idle ceiling {ceiling} ns. Median p95: {medians}. "
                   "Functional checks passed. Stable V2 latency qualification remains open.")
        print(f"::warning::{message}", file=sys.stderr)
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as stream:
                print(message, file=stream)
        return 0
    if not equivalent:
        return 1
    return 0 if latency_ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
