"""Read an authenticated fault package and bind ordinary result claims to it."""

import hashlib
import os
import stat

from fault_evidence import FAULT_ONLY_CASES, LIMIT, PACKAGE_FILES, verify_authorized_fault_report
from fault_observations import validate_ordinary_comparison, validate_session_evidence
from gate_evidence import check_binding, encode, parse


def private_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("fault evidence directory is not root-private")


def private_record(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077
                or info.st_nlink != 1 or not 0 < info.st_size <= LIMIT):
            raise ValueError("fault evidence record has unsafe metadata or size")
        raw = stream.read(LIMIT + 1)
        after = os.fstat(stream.fileno())
    if (len(raw) != info.st_size or after.st_size != info.st_size
            or (after.st_mtime_ns, after.st_ctime_ns) != (info.st_mtime_ns, info.st_ctime_ns)):
        raise ValueError("fault evidence record changed during read")
    return raw


def load_package(root, config, binding):
    """Return the exact authenticated report bytes and rows for this attempt, if present."""
    check_binding(binding)
    try:
        private_directory(root)
    except FileNotFoundError:
        return None, {}
    package = root / binding["run_id"]
    try:
        private_directory(package)
    except FileNotFoundError:
        return None, {}
    if {entry.name for entry in package.iterdir()} != set(PACKAGE_FILES):
        raise ValueError("fault evidence package has missing or unexpected files")
    records = {name: private_record(package / name) for name in PACKAGE_FILES}
    raw = records["report.json"]
    rows = verify_authorized_fault_report(
        records["plan.json"], records["plan.json.sig"], config / "owner.allowed",
        raw, records["report.json.sig"], config / "controller.allowed",
        records["absence.json"], records["absence.json.sig"], config / "observer.allowed",
        parent_binding=binding,
    )
    return raw, rows


def verify_fault_claims(result, measurement, raw, rows):
    """Require guest claims to match the report previously verified on the host."""
    reported = result.get("results") if isinstance(result, dict) else None
    if not isinstance(reported, dict):
        raise ValueError("ordinary result has no qualification rows")
    claims = {case: reported[case] for case in FAULT_ONLY_CASES & reported.keys()}
    expected = ({"report_sha256": hashlib.sha256(raw).hexdigest(), "cases": sorted(rows)}
                if raw is not None else None)
    actual = measurement["reference"].get("fault_guest")
    if encode(claims) != encode(rows) or actual != expected:
        raise ValueError("ordinary result differs from independently verified fault evidence")
    for case, field in (("P-FD-POSITIVE", "job_descriptors"),
                        ("P-JOB-DENY-POSITIVE", "job_denial_ordinary")):
        if case in reported:
            validate_ordinary_comparison(
                case, measurement["reference"].get(field), measurement.get("binding"),
                parse(raw) if raw is not None else None,
            )
    for case, field in (("P-LAUNCHER-ADMIT-POSITIVE", "reference"), ("P-AGENT-DESKTOP-POSITIVE", "desktop")):
        if case in reported:
            validate_session_evidence(case, measurement.get(field), measurement.get("binding"),
                                      parse(raw) if raw is not None else None)
