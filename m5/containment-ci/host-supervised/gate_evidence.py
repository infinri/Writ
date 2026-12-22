"""Canonical attempt binding and bounded evidence validation."""
import hashlib
import json
import math
import re


def unique(fields):
    value = {}
    for key, item in fields:
        if key in value:
            raise ValueError("duplicate field")
        value[key] = item
    return value


def reject_constant(token):
    raise ValueError(f"non-finite evidence number: {token}")


def finite_float(token):
    number = float(token)
    if not math.isfinite(number):
        reject_constant(token)
    return number


def decode(raw):
    try:
        return json.loads(
            raw.decode("ascii"), object_pairs_hook=unique,
            parse_constant=reject_constant, parse_float=finite_float,
        )
    except RecursionError as exc:
        raise ValueError("record too deeply nested") from exc


def parse(raw):
    if len(raw) > 65536:
        raise ValueError("record too large")
    return decode(raw)


REPO = "infinri/Writ"
REF = "refs/heads/v2/architecture-rebuild"
MANIFEST = "838edcdcece098bc3c7c7bbb459c3c4d4ca179c42a170df75b3ec39ae32ed264"
OBSERVATION_LIMIT = 512 * 1024
RUNNER_SETTINGS_PATH = "/etc/writ/runner-settings.json"
DEPLOYMENT_INPUT_PATHS = frozenset({
    "/etc/writ/service.governed.json", "/etc/writ/runner-provision.json",
    "/etc/writ/broker-qualification.json", "/etc/writ/runner-commands.json",
    RUNNER_SETTINGS_PATH,
})
DIGESTS = {"source_sha": 40, "base_sha": 40, "head_sha": 40, "control_sha": 40,
           "source_archive_sha256": 64, "image_sha256": 64, "manifest_sha256": 64}

EXPECTED_PAIRS = frozenset({
    "P-USERNS", "P-AGENT-USERNS", "P-FS", "P-NET", "P-PID", "P-CGROUP",
    "P-KILL", "P-LIMITS", "P-FD", "P-OPENAT2", "P-RENAME", "P-FS-TYPE",
    "P-ACL", "P-HARDLINK", "P-PEERCRED", "P-AGENT-DENY", "P-NO-SECRET",
    "P-AGENT-DESKTOP", "P-JOB-IDENTITY", "P-JOB-DENY", "P-LAUNCHER-ADMIT",
    "P-JOB-SERIAL",
})
FAULTS = frozenset({
    "LAUNCHER-PREREQUISITE-REFUSAL", "SUPERVISOR-CRASH", "BROKER-CRASH",
    "RUNTIME-PIN-REFUSAL",
})
CASES = frozenset(f"{probe}-{suffix}" for probe in EXPECTED_PAIRS for suffix in ("POSITIVE", "CONTROL"))


def encode(record):
    return (json.dumps(record, separators=(",", ":"), sort_keys=True, allow_nan=False) + "\n").encode("ascii")


def validate_observations(raw, binding):
    check_binding(binding)
    if len(raw) > OBSERVATION_LIMIT:
        raise ValueError("oversized qualification observations")
    report = decode(raw)
    if (type(report) is not dict or set(report) != {"binding", "reference", "desktop", "deployment"}
            or encode(report["binding"]) != encode(binding) or raw != encode(report)
            or not all(type(report[field]) is dict for field in ("reference", "desktop", "deployment"))):
        raise ValueError("qualification observations differ from admitted attempt")
    return report


def readiness_probes():
    return [
        {"id": name, "status": "ok", "measured_cases": [name + "-POSITIVE", name + "-CONTROL"]}
        for name in sorted(EXPECTED_PAIRS)
    ]


def validate_static_facts(facts):
    if (type(facts) is not dict or set(facts) != {"contract", "facts"}
            or facts["contract"] != "writ-static-facts/1"
            or type(facts["facts"]) is not dict or not facts["facts"]
            or not all(type(value) is str for value in facts["facts"].values())):
        raise ValueError("invalid live static facts")


def validate_deployment_proof(report, binding):
    """Check that a complete result includes the admission-bound cutover proof."""
    check_binding(binding)
    if (type(report) is not dict or set(report) != {
        "contract", "governed_ready", "blocking", "probes", "static_facts",
        "qualification_binding", "protected_input_sha256",
    } or report["contract"] != "writ-readiness/1" or report["governed_ready"] is not True
            or report["blocking"] != [] or report["probes"] != readiness_probes()
            or encode(report["qualification_binding"]) != encode(binding)):
        raise ValueError("invalid deployment proof for the admitted attempt")
    validate_static_facts(report["static_facts"])
    inputs = report["protected_input_sha256"]
    if (type(inputs) is not dict or inputs.keys() != DEPLOYMENT_INPUT_PATHS
            or any(type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value)
                   for value in inputs.values())):
        raise ValueError("deployment proof omits protected input digests")


def validate_cutover_order(results, deployment, binding, *, broker_passed):
    """Require all readiness verdicts before any reported governed cutover."""
    if deployment or broker_passed:
        passed = encode({"outcome": "pass", "exit_code": 0})
        if any(encode(results.get(case)) != passed for case in CASES):
            raise ValueError("cutover proof or broker result precedes the complete readiness matrix")
        validate_deployment_proof(deployment, binding)


def validate_broker_observation(raw, binding):
    """Check the retained summary against the producer's recovery contract."""
    check_binding(binding)
    record = parse(raw)
    if (type(record) is not dict or set(record) != {"binding", "observation"}
            or raw != encode(record) or encode(record["binding"]) != encode(binding)):
        raise ValueError("broker observation differs from the admitted attempt")

    detail = record["observation"]
    if (type(detail) is not dict or set(detail) != {
        "run_id", "source_sha", "original_broker_pid", "restarted_broker_pid",
        "workload_pids", "original_permit", "original_receipt", "original_outcome",
        "replay_refusal", "launcher_unit", "successor_permit", "successor_receipt",
        "successor_attestation",
    } or any(detail[key] != binding[key] for key in ("run_id", "source_sha"))):
        raise ValueError("broker observation differs from the admitted attempt")

    workload = detail["workload_pids"]
    if type(workload) is not list or len(workload) != 2:
        raise ValueError("broker observation requires two workload PIDs")
    pids = [detail["original_broker_pid"], detail["restarted_broker_pid"], *workload]
    if (any(type(pid) is not int or not 0 < pid < 2**31 for pid in pids)
            or len({pids[0], *workload}) != 3 or pids[0] == pids[1]):
        raise ValueError("broker observation does not identify distinct processes")

    original = detail["original_permit"]
    successor = detail["successor_permit"]
    if (type(original) is not str or not re.fullmatch(r"permit-[1-9][0-9]{0,18}", original)
            # The observed SQLite dispatch counter and its successor are signed i64.
            or int(original[7:]) >= 2**63 - 1
            or successor != f"permit-{int(original[7:]) + 1}"
            or detail["successor_attestation"] != f"att-{successor}"):
        raise ValueError("broker observation does not bind the successor")
    receipts = [detail["original_receipt"], detail["successor_receipt"]]
    if (any(type(receipt) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", receipt)
            for receipt in receipts) or receipts[0] == receipts[1]):
        raise ValueError("broker observation requires distinct scoped receipts")

    unit = detail["launcher_unit"]
    if (type(unit) is not str or not re.fullmatch(r"writ-job-launcher@[a-zA-Z0-9_.:@-]+\.service", unit)
            or detail["original_outcome"] != "unknown_reconcile"
            or detail["replay_refusal"] not in ("IDEMPOTENCY_CONFLICT", "RECONCILIATION_REQUIRED")):
        raise ValueError("broker observation does not report interrupted-run recovery")


def check_facts(facts):
    if (type(facts) is not dict or set(facts) != set(DIGESTS) | {"repo", "ref", "pr"}
            or facts["repo"] != REPO or facts["ref"] != REF):
        raise ValueError("unapproved source or target")
    if type(facts["pr"]) is not int or not 0 < facts["pr"] < 2**63 or facts["manifest_sha256"] != MANIFEST:
        raise ValueError("invalid PR or manifest")
    for key, length in DIGESTS.items():
        if type(facts[key]) is not str or not re.fullmatch("[0-9a-f]{%d}" % length, facts[key]):
            raise ValueError(key)


def check_binding(binding):
    if type(binding) is not dict or not {"run_id", "issued", "expires"} <= binding.keys():
        raise ValueError("invalid attempt binding")
    facts = {k: v for k, v in binding.items() if k not in ("run_id", "issued", "expires")}
    check_facts(facts)
    if type(binding["run_id"]) is not str or not re.fullmatch("[0-9a-f]{64}", binding["run_id"]):
        raise ValueError("invalid attempt ID")
    issued, expires = binding["issued"], binding["expires"]
    if type(issued) is not int or type(expires) is not int or issued < 0 or expires != issued + 300:
        raise ValueError("invalid admission window")


def parse_bound_result(raw, binding):
    check_binding(binding)
    result = parse(raw)
    if (type(result) is not dict or set(result) != {"binding", "results"}
            or encode(result["binding"]) != encode(binding)):
        raise ValueError("wrong evidence binding")
    if type(result["results"]) is not dict:
        raise ValueError("invalid evidence rows")
    if raw != encode(result):
        raise ValueError("noncanonical evidence")
    return result


def validate(raw, binding, manifest):
    result = parse_bound_result(raw, binding)
    if hashlib.sha256(manifest).hexdigest() != binding["manifest_sha256"]:
        raise ValueError("unexpected matrix")
    expected = {name: {"exit_code": 0, "outcome": "pass"} for name in parse(manifest)}
    if encode(result["results"]) != encode(expected):
        raise ValueError("incomplete or unsuccessful matrix")
