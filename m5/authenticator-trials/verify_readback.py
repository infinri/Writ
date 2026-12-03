#!/usr/bin/env python3
"""Check a stopped-ledger result against the exact maintenance request."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from evidence_index import unique_object


MAX_REQUEST = 4096
MAX_RESPONSE = 1024
BOOTSTRAP = "writ-bootstrap-status/1"
TRIAL = "writ-trial-readback/1"
APPROVAL_STATES = ("pending", "approved", "denied", "expired")
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
UNSIGNED_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,19})")
UTC_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{0,8}[1-9])?Z"
)


def decoded_object(data):
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(obj, dict):
        raise ValueError("expected an object")
    return obj


def terminated_record(data, limit):
    if not 0 < len(data) <= limit + 1 or not data.endswith(b"\n") or b"\n" in data[:-1]:
        raise ValueError("expected one newline-terminated record")
    return data[:-1]


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def verify(request_bytes, response_bytes):
    """Return the closed matching result or raise ValueError."""
    if len(request_bytes) > MAX_REQUEST + 1:
        raise ValueError("request exceeds its limit")
    request = decoded_object(request_bytes)
    contract = request.get("contract")
    if contract == BOOTSTRAP:
        hashed_request = terminated_record(request_bytes, MAX_REQUEST)
        subject = request.get("subject")
        if request.keys() != {"contract", "subject"} or not isinstance(subject, str) or not subject:
            raise ValueError("invalid bootstrap status request")
        subject.encode("utf-8")
        result_key = "sequence"
        result_contract = "writ-bootstrap-status-result/1"
    elif contract == TRIAL:
        if (
            len(request_bytes) > MAX_REQUEST
            or request.keys() != {"contract", "kind", "tenant", "project", "id", "fingerprint"}
            or request["kind"] not in ("approval", "signoff")
            or not all(matches(IDENTIFIER, request[key]) for key in ("tenant", "project", "id"))
            or not matches(DIGEST, request["fingerprint"])
        ):
            raise ValueError("invalid trial readback request")
        hashed_request = request_bytes
        result_key = "outcome"
        result_contract = "writ-trial-readback-result/1"
    else:
        raise ValueError("unknown request contract")

    response = decoded_object(terminated_record(response_bytes, MAX_RESPONSE))
    digest = "sha256:" + hashlib.sha256(hashed_request).hexdigest()
    if (
        response.keys() != {"contract", "request_digest", result_key}
        or response["contract"] != result_contract
        or response["request_digest"] != digest
    ):
        raise ValueError("response contract or request digest mismatch")

    value = response[result_key]
    if value is None:
        return response
    if contract == BOOTSTRAP:
        if not matches(UNSIGNED_DECIMAL, value) or int(value) > 2**64 - 1:
            raise ValueError("invalid bootstrap audit sequence")
    elif request["kind"] == "approval":
        if value not in APPROVAL_STATES:
            raise ValueError("invalid approval status")
    elif (
        not isinstance(value, dict)
        or value.keys() != {"expires_at", "revoked", "consumed"}
        or not matches(UTC_TIMESTAMP, value["expires_at"])
        or type(value["revoked"]) is not bool
        or type(value["consumed"]) is not bool
    ):
        raise ValueError("invalid signoff status")
    return response


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="private file containing the exact request bytes")
    args = parser.parse_args()
    try:
        with args.request.open("rb") as stream:
            request = stream.read(MAX_REQUEST + 2)
        result = verify(request, sys.stdin.buffer.read(MAX_RESPONSE + 2))
        print(json.dumps(result, sort_keys=True))
    except (OSError, ValueError, RecursionError):
        print("Maintenance result could not be verified", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
