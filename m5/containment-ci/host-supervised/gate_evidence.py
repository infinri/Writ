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
DIGESTS = {"source_sha": 40, "base_sha": 40, "head_sha": 40, "control_sha": 40,
           "source_archive_sha256": 64, "image_sha256": 64, "manifest_sha256": 64}


def encode(record):
    return (json.dumps(record, separators=(",", ":"), sort_keys=True, allow_nan=False) + "\n").encode("ascii")


def validate_observations(raw, binding):
    if len(raw) > OBSERVATION_LIMIT:
        raise ValueError("oversized qualification observations")
    report = decode(raw)
    if (type(report) is not dict or set(report) != {"binding", "reference", "desktop", "deployment"}
            or encode(report["binding"]) != encode(binding) or raw != encode(report)
            or not all(type(report[field]) is dict for field in ("reference", "desktop", "deployment"))):
        raise ValueError("qualification observations differ from admitted attempt")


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


def validate(raw, binding, manifest):
    check_binding(binding)
    if hashlib.sha256(manifest).hexdigest() != binding["manifest_sha256"]:
        raise ValueError("unexpected matrix")
    result = parse(raw)
    if type(result) is not dict or set(result) != {"binding", "results"} or encode(result["binding"]) != encode(binding):
        raise ValueError("wrong evidence binding")
    expected = {name: {"exit_code": 0, "outcome": "pass"} for name in parse(manifest)}
    if encode(result["results"]) != encode(expected):
        raise ValueError("incomplete or unsuccessful matrix")
    if raw != encode(result):
        raise ValueError("noncanonical evidence")
