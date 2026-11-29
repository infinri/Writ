"""Check the shape of an offline, sanitized real-authenticator evidence index."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys


CASES = tuple(f"RA-{index:02}" for index in range(1, 10))
DEVICE_CLASSES = {"roaming_fido2", "platform_passkey"}
CASE_STATUSES = {"pending", "pass", "fail", "blocked", "inconclusive"}
OBSERVATIONS = {"yes", "no", "unknown"}
VERIFIER_OBSERVATIONS = {"observed", "not_reached", "unknown"}


class EvidenceError(ValueError):
    """A malformed index. Messages omit the values supplied by the index."""


def require_members(value, required, location):
    if not isinstance(value, dict) or value.keys() != required:
        raise EvidenceError(f"{location} must contain the documented fields")


def require_choice(value, choices, location):
    if not isinstance(value, str) or value not in choices:
        raise EvidenceError(f"{location} has an unknown value")


def require_label(value, location):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) is None:
        raise EvidenceError(f"{location} must be an opaque local label")


def summarize(index):
    """Return case counts and verifier observations without interpreting evidence."""
    require_members(index, {"run_id", "source_sha", "device_class", "cases", "verifier"}, "index")
    require_label(index["run_id"], "run ID")
    source_sha = index["source_sha"]
    if not isinstance(source_sha, str) or re.fullmatch(r"[0-9a-f]{40}", source_sha) is None:
        raise EvidenceError("source SHA must be a full lowercase Git revision")
    require_choice(index["device_class"], DEVICE_CLASSES, "device class")

    cases = index["cases"]
    require_members(cases, set(CASES), "cases")
    counts = Counter()
    for case in CASES:
        row = cases[case]
        require_members(row, {"status", "assertion_delivered", "fresh_uv", "evidence_ref"}, case)
        status = row["status"]
        delivered = row["assertion_delivered"]
        fresh_uv = row["fresh_uv"]
        require_choice(status, CASE_STATUSES, f"{case} status")
        require_choice(delivered, OBSERVATIONS, f"{case} assertion delivery")
        require_choice(fresh_uv, OBSERVATIONS, f"{case} fresh UV")
        if status == "pending":
            if row["evidence_ref"] is not None or delivered != "unknown" or fresh_uv != "unknown":
                raise EvidenceError(f"{case} is pending with recorded observations")
        else:
            require_label(row["evidence_ref"], f"{case} evidence reference")
        counts[status] += 1

    verifier = index["verifier"]
    require_members(verifier, {"non_uv_refusal", "origin_refusal"}, "verifier")
    for field, case in (("non_uv_refusal", "RA-06"), ("origin_refusal", "RA-07")):
        observation = verifier[field]
        require_choice(observation, VERIFIER_OBSERVATIONS, field)
        if observation == "observed" and cases[case]["assertion_delivered"] != "yes":
            raise EvidenceError(f"{case} verifier observation requires confirmed assertion delivery")

    return {
        "device_class": index["device_class"],
        "case_counts": {status: counts[status] for status in sorted(CASE_STATUSES)},
        "verifier": dict(verifier),
    }


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise EvidenceError("index contains a repeated JSON member")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path, help="sanitized JSON evidence index")
    args = parser.parse_args()
    try:
        source = args.index.read_text(encoding="utf-8")
        index = json.loads(source, object_pairs_hook=unique_object)
        print(json.dumps(summarize(index), sort_keys=True))
    except EvidenceError as error:
        print(f"Invalid evidence index: {error}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError, ValueError, RecursionError):
        print("Could not read a valid UTF-8 JSON index", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
