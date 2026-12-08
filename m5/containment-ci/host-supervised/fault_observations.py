"""Evaluate the two paired controls from their measured, attempt-bound observations."""

from descriptor_evidence import descriptor_control_verified, descriptor_positive_verified
from gate_evidence import encode
from trial_measurement import verified_measurement
from job_denial_evidence import validate_job_denial_comparison, validate_job_denial_pair


def validate_comparison_controls(observations, parent_binding, child_binding, approved_artifacts):
    if "P-FD-CONTROL" in observations:
        descriptor_control(observations["P-FD-CONTROL"], parent_binding, child_binding, approved_artifacts)
    if "P-JOB-DENY-CONTROL" in observations:
        primary, independent = paired_measurements(
            observations["P-JOB-DENY-CONTROL"], "P-JOB-DENY-CONTROL", parent_binding, child_binding, approved_artifacts,
        )
        validate_job_denial_comparison(
            primary, trusted_child_observations=independent, parent_binding=parent_binding,
            child_binding=child_binding, approved_artifacts=approved_artifacts,
        )


def descriptor_control(envelope, parent, child, artifacts):
    if envelope is None:
        raise ValueError("missing authenticated paired descriptor control")
    record = verified_measurement(envelope, "P-FD-CONTROL", parent, child, artifacts)
    if not descriptor_control_verified(record, parent, child, artifacts):
        raise ValueError("incomplete descriptor control observations")
    return record


def paired_measurements(record, case, parent, child, artifacts):
    if type(record) is not dict or record.keys() != {"primary", "measurement"}:
        raise ValueError("row lacks independently verified trial measurements")
    return record["primary"], verified_measurement(record["measurement"], case, parent, child, artifacts)


def validate_ordinary_comparison(case, observation, binding, fault_report):
    """Evaluate ordinary evidence against the independently admitted artifact plan."""
    if fault_report is None or encode(fault_report["parent_binding"]) != encode(binding):
        raise ValueError("ordinary comparison lacks its authenticated parent-bound fault report")
    artifacts = fault_report["artifacts"]
    if case == "P-FD-POSITIVE":
        child = fault_report["child_binding"]
        control = descriptor_control(fault_report["observations"].get("P-FD-CONTROL"), binding, child, artifacts)
        baseline, status = paired_measurements(observation, case, binding, child, artifacts)
        if type(baseline) is not dict or "status_comparison" in baseline:
            raise ValueError("descriptor baseline contains an unbound status comparison")
        observation = baseline | {"status_comparison": status}
        if not descriptor_positive_verified(observation, binding, artifacts):
            raise ValueError("incomplete ordinary descriptor observations")
        fault_status = control["status_trial"]["status_comparison"]
        if observation["status_comparison"]["observed_status_exit"] != fault_status["observed_status_exit"]:
            raise ValueError("descriptor trials compared different status inputs")
    elif case == "P-JOB-DENY-POSITIVE":
        comparison = fault_report["observations"].get("P-JOB-DENY-CONTROL")
        if comparison is None:
            raise ValueError("missing authenticated job denial comparison")
        child = fault_report["child_binding"]
        comparison, child_view = paired_measurements(comparison, "P-JOB-DENY-CONTROL", binding, child, artifacts)
        ordinary, parent_view = paired_measurements(observation, case, binding, child, artifacts)
        validate_job_denial_pair(
            ordinary, comparison, trusted_child_observations=child_view, trusted_parent_observations=parent_view, parent_binding=binding,
            child_binding=fault_report["child_binding"], approved_artifacts=artifacts,
        )
    else:
        raise ValueError("unrecognized ordinary comparison")


def validate_session_evidence(case, primary, binding, fault_report):
    from admission_evidence import admission_verified
    from desktop_evidence import desktop_lifetime_verified, desktop_positive_checks

    if fault_report is None or encode(fault_report["parent_binding"]) != encode(binding):
        raise ValueError("session evidence lacks an admitted trial key")
    artifacts = fault_report["artifacts"]
    try:
        if case == "P-LAUNCHER-ADMIT-POSITIVE":
            report = primary["launcher_admission"]
            observed = verified_measurement(report.get("overflow_measurement"), case, binding,
                                            fault_report["child_binding"], artifacts)
            complete = admission_verified(binding, primary["launcher_root_peer"], report, observed, artifacts)
        elif case == "P-AGENT-DESKTOP-POSITIVE":
            observed = verified_measurement(primary.get("lifetime_measurement"), case, binding,
                                            fault_report["child_binding"], artifacts)
            complete = all(desktop_positive_checks(primary, binding=binding).values()) and desktop_lifetime_verified(primary, observed)
        else:
            raise ValueError("unexpected session evidence case")
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError("malformed session evidence for " + case) from exc
    if not complete:
        raise ValueError("incomplete observations for " + case)
