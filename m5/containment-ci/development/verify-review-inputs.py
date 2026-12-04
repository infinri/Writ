#!/usr/bin/env python3
"""Check local inputs and optional stopped-disk records against an M5a attempt binding."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys


CONTROL_DIR = Path(__file__).resolve().parents[1] / "host-supervised"
sys.path.insert(0, str(CONTROL_DIR))

from authority import APPROVAL_NAMESPACE, absence_record, read_evidence_record, verify_signature  # noqa: E402
from fault_evidence import ABSENCE_NAMESPACE, FAULT_ONLY_CASES, verify_authorized_fault_report  # noqa: E402
from fault_package import verify_fault_claims  # noqa: E402
from fault_publication import (  # noqa: E402
    PACKAGE_DIR, PACKAGE_FILES, RECORD_STEM, verify_signed_fault_link,
)
from gate_evidence import (  # noqa: E402
    DEPLOYMENT_INPUT_PATHS, OBSERVATION_LIMIT, check_binding, encode, parse, parse_bound_result, validate,
    validate_broker_observation, validate_cutover_order, validate_deployment_proof, validate_observations,
)
from resolve_facts import digest, verify_archive  # noqa: E402


MANIFEST_PATH = "m5/containment-ci/host-supervised/required-results.json"


def git(checkout, *args):
    return subprocess.check_output(
        ["/usr/bin/git", "--no-replace-objects", "-C", checkout, *args],
        timeout=30,
    )


def verify_stopped_disk_records(evidence, binding, manifest, expected_inputs=None, prepared_inputs=None):
    result = read_evidence_record(evidence / "stopped-disk-result.json")
    validate(result, binding, manifest)
    observed = validate_observations(read_evidence_record(evidence / "observations.json", limit=OBSERVATION_LIMIT), binding)
    deployment = observed["deployment"]
    validate_deployment_proof(deployment, binding)
    verify_deployment_inputs(deployment, binding, expected_inputs, prepared_inputs)
    validate_broker_observation(read_evidence_record(evidence / "broker-crash.json"), binding)
    return result, observed


def verify_deployment_inputs(deployment, binding, expected_inputs, prepared_inputs):
    if not deployment and (expected_inputs is not None or prepared_inputs is not None):
        raise ValueError("expected deployment inputs require a retained deployment proof")
    if expected_inputs is not None:
        raw = read_evidence_record(expected_inputs)
        expected = parse(raw)
        if (type(expected) is not dict or set(expected) != {"binding", "protected_input_sha256"}
                or raw != encode(expected) or encode(expected["binding"]) != encode(binding)):
            raise ValueError("expected deployment inputs differ from the admitted attempt")
        compare_deployment_digests(deployment, expected["protected_input_sha256"])
    if prepared_inputs is not None:
        compare_deployment_digests(deployment, {
            path: hashlib.sha256(read_evidence_record(prepared_inputs / Path(path).name)).hexdigest()
            for path in sorted(DEPLOYMENT_INPUT_PATHS)
        })


def verify_incomplete_records(evidence, binding, manifest, expected_inputs, prepared_inputs, fault_evidence):
    """Read the guest's reported rows without treating them as signed evidence."""
    raw = read_evidence_record(evidence / "stopped-disk-result.json")
    record = parse_bound_result(raw, binding)
    results = record["results"]
    required = set(parse(manifest))
    if (type(results) is not dict or not results.keys() < required
            or any(encode(row) != encode({"outcome": "pass", "exit_code": 0}) for row in results.values())):
        raise ValueError("incomplete result must report a strict subset of the pinned matrix")

    observed = validate_observations(read_evidence_record(evidence / "observations.json", limit=OBSERVATION_LIMIT), binding)
    deployment = observed["deployment"]
    validate_cutover_order(results, deployment, binding, broker_passed="BROKER-CRASH" in results)
    verify_deployment_inputs(deployment, binding, expected_inputs, prepared_inputs)
    broker_path = evidence / "broker-crash.json"
    if "BROKER-CRASH" in results:
        validate_broker_observation(read_evidence_record(broker_path), binding)
    else:
        try:
            broker_path.lstat()
        except FileNotFoundError:
            pass
        else:
            raise ValueError("retained broker observation has no matching stopped-disk result")
    if fault_evidence is not None:
        verify_fault_claims(record, observed, *fault_evidence)
    return sorted(required - results.keys())


def compare_deployment_digests(deployment, expected):
    actual = deployment["protected_input_sha256"]
    if type(expected) is not dict or expected.keys() != actual.keys():
        raise ValueError("independent digest inventory must name the five governed inputs")
    mismatched = sorted(path for path in actual if expected[path] != actual[path])
    if mismatched:
        raise ValueError("reported deployment inputs differ from the independent digest inventory: "
                         + ", ".join(mismatched))


def read_fault_package(directory):
    if {path.name for path in directory.iterdir()} != set(PACKAGE_FILES):
        raise ValueError("fault package has missing or unexpected files")
    return {name: read_evidence_record(directory / name) for name in PACKAGE_FILES}


def verify_child_copy(package, signers, binding):
    records = read_fault_package(package)
    report = records["report.json"]
    rows = verify_authorized_fault_report(
        records["plan.json"], records["plan.json.sig"], signers / "owner.allowed",
        report, records["report.json.sig"], signers / "controller.allowed",
        records["absence.json"], records["absence.json.sig"], signers / "observer.allowed",
        parent_binding=binding,
    )
    return report, rows


def verify_absence_copy(receipt_path, signature, signers, binding, evidence_digest):
    receipt = read_evidence_record(receipt_path)
    if receipt != absence_record(binding, evidence_digest):
        raise ValueError("ordinary absence receipt differs from the expected attempt and evidence digest")
    verify_signature(signers, read_evidence_record(signature), receipt, "observer", ABSENCE_NAMESPACE)


def verify_ordinary_result(evidence, controller_signers, binding, manifest):
    result = read_evidence_record(evidence / "result.json")
    validate(result, binding, manifest)
    verify_signature(controller_signers, read_evidence_record(evidence / "result.sig"),
                     result, "controller", "writ-m5a12-results-v1")
    return result


def verify_recovered_absence(evidence, receipt, signature, signers, binding, manifest):
    result = verify_ordinary_result(evidence, signers / "controller.allowed", binding, manifest)
    verify_absence_copy(receipt, signature, signers / "observer.allowed", binding,
                        hashlib.sha256(result).hexdigest())
    return result


def verify_publication_copy(evidence, receipts, signers, binding, manifest):
    """Authenticate retained publication inputs without opening a ledger or contacting GitHub."""
    result = verify_ordinary_result(evidence, signers / "controller.allowed", binding, manifest)

    run_id = binding["run_id"]
    verify_absence_copy(receipts / (run_id + ".json"), receipts / (run_id + ".sig"),
                        signers / "observer.allowed", binding, hashlib.sha256(result).hexdigest())

    records = read_fault_package(evidence / PACKAGE_DIR)
    report, rows = verify_signed_fault_link(
        binding, result, records, read_evidence_record(evidence / (RECORD_STEM + ".json")),
        read_evidence_record(evidence / (RECORD_STEM + ".sig")), signers,
    )
    return result, report, rows


def verify_inputs(checkout, source_archive, binding_bytes, image=None, *, stopped_disk=None,
                  expected_deployment_inputs=None, prepared_deployment_inputs=None, publication=None,
                  owner_approval=None, incomplete_stopped_disk=None, fault_package=None,
                  incomplete_absence=None, recovered_absence=None):
    if fault_package is not None and publication is not None:
        raise ValueError("a standalone child package cannot be combined with signed publication evidence")
    if incomplete_absence is not None and (stopped_disk is not None or publication is not None):
        raise ValueError("an incomplete absence copy cannot be combined with complete or signed publication evidence")
    if incomplete_stopped_disk is not None and (stopped_disk is not None or publication is not None):
        raise ValueError("incomplete review cannot be combined with complete or signed publication evidence")
    if recovered_absence is not None and any(
        option is not None for option in (incomplete_absence, incomplete_stopped_disk, publication)
    ):
        raise ValueError("recovered absence requires an evidenced attempt outside publication review")
    if ((expected_deployment_inputs is not None or prepared_deployment_inputs is not None)
            and stopped_disk is None and incomplete_stopped_disk is None):
        raise ValueError("expected deployment inputs require stopped-disk records")
    binding = parse(binding_bytes)
    check_binding(binding)
    if binding_bytes != encode(binding):
        raise ValueError("attempt binding must be canonical")

    if owner_approval is not None:
        signature, owner_signers = owner_approval
        verify_signature(owner_signers, read_evidence_record(signature), binding_bytes,
                         "owner", APPROVAL_NAMESPACE)

    source = binding["source_sha"]
    control = binding["control_sha"]
    parents = git(checkout, "show", "-s", "--format=%H %P", source).decode("ascii").split()
    if parents != [source, binding["base_sha"], binding["head_sha"]]:
        raise ValueError("source commit does not bind the approved merge parents")
    if git(checkout, "cat-file", "-t", control).strip() != b"commit":
        raise ValueError("control revision must identify a commit")
    for revision in (source, control):
        object_name = f"{revision}:{MANIFEST_PATH}"
        if (git(checkout, "cat-file", "-t", object_name).strip() != b"blob"
                or not 0 < int(git(checkout, "cat-file", "-s", object_name)) <= 65536):
            raise ValueError(f"invalid manifest object at {revision}")
        manifest = git(checkout, "cat-file", "blob", object_name)
        if hashlib.sha256(manifest).hexdigest() != binding["manifest_sha256"]:
            raise ValueError(f"manifest differs from the binding at {revision}")

    if verify_archive(checkout, source_archive, source) != binding["source_archive_sha256"]:
        raise ValueError("canonical source archive differs from the bound digest")
    if image is not None and digest(image) != binding["image_sha256"]:
        raise ValueError("image digest differs from the binding")
    child = verify_child_copy(*fault_package, binding) if fault_package is not None else None
    if incomplete_absence is not None:
        verify_absence_copy(*incomplete_absence, binding, None)
    recovered = None
    if recovered_absence is not None:
        recovered = verify_recovered_absence(*recovered_absence, binding, manifest)
    if incomplete_stopped_disk is not None:
        return verify_incomplete_records(
            incomplete_stopped_disk, binding, manifest, expected_deployment_inputs, prepared_deployment_inputs,
            child,
        )
    published = verify_publication_copy(*publication, binding, manifest) if publication is not None else None
    if stopped_disk is not None:
        # Both Git revisions above carry the identical pinned manifest digest.
        result, observed = verify_stopped_disk_records(
            stopped_disk, binding, manifest, expected_deployment_inputs, prepared_deployment_inputs,
        )
        if recovered is not None and result != recovered:
            raise ValueError("stopped-disk result differs from the signed recovered result")
        if published is not None:
            signed_result, report, rows = published
            if result != signed_result:
                raise ValueError("stopped-disk result differs from the signed ordinary result")
            verify_fault_claims(parse(result), observed, report, rows)
        if child is not None:
            verify_fault_claims(parse(result), observed, *child)
    elif recovered is not None and child is not None:
        _, rows = child
        reported = parse(recovered)["results"]
        if {case: reported[case] for case in FAULT_ONLY_CASES} != rows:
            raise ValueError("signed recovered result differs from the authenticated child rows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trusted_checkout", type=Path)
    parser.add_argument("source_archive", type=Path)
    parser.add_argument("binding", type=Path)
    parser.add_argument("--image", type=Path)
    parser.add_argument("--owner-approval", nargs=2, type=Path,
                        metavar=("APPROVAL_SIGNATURE", "OWNER_ALLOWED_SIGNERS"),
                        help="authenticate the exact supplied binding against independently pinned owner signers")
    stopped_disk = parser.add_mutually_exclusive_group()
    stopped_disk.add_argument("--stopped-disk", type=Path, metavar="REVIEW_DIRECTORY",
                              help="check a local copy of the complete stopped-disk records")
    stopped_disk.add_argument("--incomplete-stopped-disk", type=Path, metavar="REVIEW_DIRECTORY",
                              help="list missing rows from an incomplete, unsigned stopped-disk result")
    parser.add_argument("--expected-deployment-inputs", type=Path, metavar="DIGEST_INVENTORY",
                        help="compare deployment digests with the independently prepared inventory")
    parser.add_argument("--prepared-deployment-inputs", type=Path, metavar="PREPARED_DIRECTORY",
                        help="hash the five independently retained deployment inputs and compare them")
    parser.add_argument("--publication-copy", nargs=3, type=Path,
                        metavar=("EVIDENCE_DIRECTORY", "RECEIPT_DIRECTORY", "TRUSTED_SIGNERS"),
                        help="authenticate a publication evidence copy with independently pinned public signers")
    parser.add_argument("--fault-package-copy", nargs=2, type=Path,
                        metavar=("FAULT_PACKAGE_DIRECTORY", "TRUSTED_SIGNERS"),
                        help="authenticate a child fault package and compare any supplied stopped-disk result")
    absence = parser.add_mutually_exclusive_group()
    absence.add_argument("--incomplete-absence-copy", nargs=3, type=Path,
                        metavar=("RECEIPT", "RECEIPT_SIGNATURE", "OBSERVER_ALLOWED_SIGNERS"),
                        help="authenticate the ordinary absence receipt for an attempt without a signed result")
    absence.add_argument("--recovered-absence-copy", nargs=4, type=Path,
                         metavar=("EVIDENCE_DIRECTORY", "RECEIPT", "RECEIPT_SIGNATURE", "TRUSTED_SIGNERS"),
                         help="authenticate the retained signed result and its digest-bound absence receipt")
    args = parser.parse_args()
    try:
        missing = verify_inputs(
            args.trusted_checkout, args.source_archive, read_evidence_record(args.binding), args.image,
            stopped_disk=args.stopped_disk, expected_deployment_inputs=args.expected_deployment_inputs,
            prepared_deployment_inputs=args.prepared_deployment_inputs, publication=args.publication_copy,
            owner_approval=args.owner_approval, incomplete_stopped_disk=args.incomplete_stopped_disk,
            fault_package=args.fault_package_copy,
            incomplete_absence=args.incomplete_absence_copy,
            recovered_absence=args.recovered_absence_copy,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"verification failed: {error}\n")
    inputs = "Source, manifest and image" if args.image is not None else "Source and manifest"
    print(f"{inputs} match the supplied attempt binding.")
    if missing is not None:
        print("The incomplete, unsigned stopped-disk records match the supplied attempt binding.")
        print("Unreported rows: " + ", ".join(missing))
    if args.stopped_disk is not None:
        print("The 48-row result, 44-case cutover proof and broker summary match the attempt binding.")
    if args.expected_deployment_inputs is not None:
        print("The protected input digests match the supplied independent inventory.")
    if args.prepared_deployment_inputs is not None:
        print("The protected input digests match the independently retained input bytes.")
    if args.publication_copy is not None:
        print("The signed ordinary result, both absence receipts and the authorized fault package match.")
    if args.fault_package_copy is not None:
        if args.stopped_disk is not None or args.incomplete_stopped_disk is not None:
            print("The stopped-disk result's fault claims match the authenticated child report and absence receipt.")
        else:
            print("The authenticated child report and absence receipt match the approved child plan.")
    if args.incomplete_absence_copy is not None:
        print("The ordinary absence receipt authenticates cleanup for the incomplete attempt.")
    if args.recovered_absence_copy is not None:
        print("The observer receipt authenticates cleanup bound to the exact signed ordinary result.")
    if args.owner_approval is not None:
        print("The owner signature authenticates the exact supplied attempt binding.")
    print("Live measurements and protected publication status require independent review.")


if __name__ == "__main__":
    main()
