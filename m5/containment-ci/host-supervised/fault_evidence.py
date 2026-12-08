"""Verify separate fault-guest evidence in the protected host control plane."""

import hashlib
from pathlib import Path
import re

from authority import absence_record, verify_signature
from fault_observations import validate_comparison_controls
from gate_evidence import MANIFEST, check_binding, encode, parse

MEASURED_CONTRACT = "writ-m5a12-fault-report/2"
REPORT_NAMESPACE = "writ-m5a12-fault-results-v1"
ABSENCE_NAMESPACE = "writ-m5a12-absence-v1"
MANIFEST_PATH = Path(__file__).with_name("required-results.json")
PACKAGE_FILES = (
    "plan.json", "plan.json.sig", "report.json", "report.json.sig", "absence.json", "absence.json.sig",
)
LIMIT = 65536
ATTEMPT_FIELDS = {"run_id", "issued", "expires", "image_sha256"}
FAULT_ONLY_CASES = frozenset({
    "P-NET-CONTROL", "P-PID-CONTROL", "P-FD-CONTROL", "P-JOB-IDENTITY-CONTROL",
    "P-JOB-DENY-CONTROL", "P-LAUNCHER-ADMIT-CONTROL",
})


def validate_report_bindings(parent_binding, child_binding, approved_artifacts, required_cases):
    check_binding(parent_binding)
    check_binding(child_binding)
    if (any(child_binding[key] != value for key, value in parent_binding.items()
            if key not in ATTEMPT_FIELDS)
            or parent_binding["run_id"] == child_binding["run_id"]
            or parent_binding["image_sha256"] == child_binding["image_sha256"]):
        raise ValueError("fault attempt must use the parent source and a separate fault image")

    with MANIFEST_PATH.open("rb") as manifest_file:
        manifest = manifest_file.read(65537)
    if hashlib.sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError("fault case allowlist does not match the pinned matrix")
    control_ids = {case for case in parse(manifest) if case.endswith("-CONTROL")}
    cases = set(required_cases)
    if not cases or not cases <= FAULT_ONLY_CASES or not FAULT_ONLY_CASES <= control_ids:
        raise ValueError("expected an approved nonempty set of matrix control cases")
    if (type(approved_artifacts) is not dict or not approved_artifacts
            or any(type(name) is not str or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", name)
                   or type(digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", digest)
                   for name, digest in approved_artifacts.items())):
        raise ValueError("expected approved SHA-256 artifact bindings")

    return cases


def validate_fault_report_payload(raw, *, parent_binding, child_binding, approved_artifacts,
                                  required_cases):
    cases = validate_report_bindings(parent_binding, child_binding, approved_artifacts, required_cases)
    rows = {name: {"exit_code": 0, "outcome": "pass"} for name in cases}
    observed = parse(raw)
    if type(observed) is not dict or observed.get("contract") != MEASURED_CONTRACT:
        raise ValueError("fault report lacks stopped-disk case observations")
    observations = observed.get("observations")
    if (type(observations) is not dict or observations.keys() != cases
            or any(type(record) is not dict or not record for record in observations.values())):
        raise ValueError("fault report lacks exact case observations")
    expected = {
        "contract": MEASURED_CONTRACT,
        "parent_binding": parent_binding,
        "child_binding": child_binding,
        "artifacts": approved_artifacts,
        "results": rows,
        "observations": observations,
    }
    if raw != encode(expected):
        raise ValueError("fault report mismatches the approved bindings, artifacts or case results")
    validate_comparison_controls(observations, parent_binding, child_binding, approved_artifacts)
    return rows


def verify_fault_report(raw, signature, controller_signers, receipt, receipt_signature,
                        observer_signers, *, parent_binding, child_binding, approved_artifacts,
                        required_cases):
    """Return passing control rows with authenticated, independently cleaned evidence."""
    rows = validate_fault_report_payload(
        raw, parent_binding=parent_binding, child_binding=child_binding,
        approved_artifacts=approved_artifacts, required_cases=required_cases,
    )
    if receipt != absence_record(child_binding, hashlib.sha256(raw).hexdigest()):
        raise ValueError("fault cleanup receipt mismatches the child attempt or report digest")
    verify_signature(controller_signers, signature, raw, "controller", REPORT_NAMESPACE)
    verify_signature(observer_signers, receipt_signature, receipt, "observer", ABSENCE_NAMESPACE)
    return rows


PLAN_CONTRACT = "writ-m5a12-fault-plan/1"
PLAN_NAMESPACE = "writ-m5a12-fault-plan-v1"


def verify_fault_plan(plan, plan_signature, owner_signers, *, parent_binding):
    """Return the exact parent-bound child plan authenticated by the owner."""
    check_binding(parent_binding)
    payload = parse(plan)
    if (type(payload) is not dict
            or set(payload) != {"contract", "parent_binding", "child_binding", "artifacts", "cases"}
            or payload["contract"] != PLAN_CONTRACT
            or encode(payload["parent_binding"]) != encode(parent_binding)
            or encode(payload) != plan):
        raise ValueError("fault plan differs from the admitted parent attempt")
    cases = payload["cases"]
    if (type(cases) is not list or any(type(case) is not str for case in cases)
            or sorted(set(cases)) != cases):
        raise ValueError("expected canonical fault plan cases")
    validate_report_bindings(parent_binding, payload["child_binding"], payload["artifacts"], cases)
    verify_signature(owner_signers, plan_signature, plan, "owner", PLAN_NAMESPACE)
    return payload


def verify_authorized_fault_report(plan, plan_signature, owner_signers, raw, signature, controller_signers,
                                   receipt, receipt_signature, observer_signers, *, parent_binding):
    """Derive the child and approved case inputs from a separate owner signature."""
    payload = verify_fault_plan(plan, plan_signature, owner_signers, parent_binding=parent_binding)
    return verify_fault_report(
        raw, signature, controller_signers, receipt, receipt_signature, observer_signers,
        parent_binding=parent_binding, child_binding=payload["child_binding"],
        approved_artifacts=payload["artifacts"], required_cases=payload["cases"],
    )
