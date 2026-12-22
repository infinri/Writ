"""Reverify child evidence from the protected publisher's read-only mirror."""

import hashlib
import stat

from authority import read_evidence_record, verify_signature
from fault_evidence import FAULT_ONLY_CASES, PACKAGE_FILES, verify_authorized_fault_report
from gate_evidence import check_binding, encode, parse

CONTRACT = "writ-m5a12-fault-provenance/1"
NAMESPACE = "writ-m5a12-fault-provenance-v1"
RECORD_STEM = "fault-provenance"
PACKAGE_DIR = "fault-package"
ROOT_UID = 0


def fault_provenance(binding, result_raw, fault_report_raw):
    """Bind the exact ordinary result and verified child report to the parent."""
    check_binding(binding)
    return encode({
        "contract": CONTRACT,
        "binding": binding,
        "result_sha256": hashlib.sha256(result_raw).hexdigest(),
        "fault_report_sha256": hashlib.sha256(fault_report_raw).hexdigest(),
    })


def protected_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID
            or info.st_mode & 0o027):
        raise ValueError("publication evidence directory must be root-owned and group-read-only")


def read_record(path):
    return read_evidence_record(path, ROOT_UID)


def verify_fault_publication(evidence_dir, config, binding, result_raw):
    """Verify the child package and its link to an already validated ordinary result.

    The caller separately validates the ordinary result, full manifest and
    parent cleanup and holds the existing publication fence.
    """
    protected_directory(evidence_dir)
    package = evidence_dir / PACKAGE_DIR
    protected_directory(package)
    if {path.name for path in package.iterdir()} != set(PACKAGE_FILES):
        raise ValueError("publication fault package has missing or unexpected files")
    records = {name: read_record(package / name) for name in PACKAGE_FILES}
    proof = read_record(evidence_dir / (RECORD_STEM + ".json"))
    proof_signature = read_record(evidence_dir / (RECORD_STEM + ".sig"))
    verify_signed_fault_link(binding, result_raw, records, proof, proof_signature, config)


def verify_signed_fault_link(binding, result_raw, records, proof, proof_signature, config):
    """Verify exact signed record bytes against separately trusted public signers."""
    result = parse(result_raw)
    if (type(result) is not dict or set(result) != {"binding", "results"}
            or encode(result["binding"]) != encode(binding) or type(result["results"]) is not dict
            or encode(result) != result_raw):
        raise ValueError("publication evidence has the wrong ordinary result binding")

    report_raw = records["report.json"]
    if proof != fault_provenance(binding, result_raw, report_raw):
        raise ValueError("signed provenance differs from the ordinary result or child report")
    controller_signers = config / "controller.allowed"
    verify_signature(controller_signers, proof_signature, proof, "controller", NAMESPACE)
    rows = verify_authorized_fault_report(
        records["plan.json"], records["plan.json.sig"], config / "owner.allowed",
        report_raw, records["report.json.sig"], controller_signers,
        records["absence.json"], records["absence.json.sig"], config / "observer.allowed",
        parent_binding=binding,
    )
    actual = {name: result["results"][name] for name in FAULT_ONLY_CASES & result["results"].keys()}
    if encode(actual) != encode(rows):
        raise ValueError("ordinary fault claims differ from authenticated child rows")
    return report_raw, rows
