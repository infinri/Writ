"""Evaluate the two paired controls from their measured, attempt-bound observations."""

from descriptor_evidence import descriptor_control_verified, descriptor_positive_verified
from gate_evidence import encode
from job_denial_evidence import validate_job_denial_comparison, validate_job_denial_pair


def validate_comparison_controls(observations, parent_binding, child_binding, approved_artifacts):
    if "P-FD-CONTROL" in observations and not descriptor_control_verified(
        observations["P-FD-CONTROL"], parent_binding, child_binding, approved_artifacts,
    ):
        raise ValueError("incomplete descriptor control observations")
    if "P-JOB-DENY-CONTROL" in observations:
        validate_job_denial_comparison(
            observations["P-JOB-DENY-CONTROL"], parent_binding=parent_binding,
            child_binding=child_binding, approved_artifacts=approved_artifacts,
        )


def validate_ordinary_comparison(case, observation, binding, fault_report):
    """Evaluate ordinary evidence against the independently admitted artifact plan."""
    if fault_report is None or encode(fault_report["parent_binding"]) != encode(binding):
        raise ValueError("ordinary comparison lacks its authenticated parent-bound fault report")
    artifacts = fault_report["artifacts"]
    if case == "P-FD-POSITIVE":
        control = fault_report["observations"].get("P-FD-CONTROL")
        if not descriptor_control_verified(control, binding, fault_report["child_binding"], artifacts):
            raise ValueError("missing authenticated paired descriptor control")
        if not descriptor_positive_verified(observation, binding, artifacts):
            raise ValueError("incomplete ordinary descriptor observations")
        fault_status = control["status_trial"]["status_comparison"]
        if observation["status_comparison"]["observed_status_exit"] != fault_status["observed_status_exit"]:
            raise ValueError("descriptor trials compared different status inputs")
    elif case == "P-JOB-DENY-POSITIVE":
        comparison = fault_report["observations"].get("P-JOB-DENY-CONTROL")
        if comparison is None:
            raise ValueError("missing authenticated job denial comparison")
        validate_job_denial_pair(
            observation, comparison, parent_binding=binding,
            child_binding=fault_report["child_binding"], approved_artifacts=artifacts,
        )
    else:
        raise ValueError("unrecognized ordinary comparison")
