"""Read-only J-9 descriptor comparisons for records inside an authenticated attempt."""

import re

from gate_evidence import check_binding, encode


def matches(pattern, value):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def integer(value, minimum=0):
    return type(value) is int and minimum <= value < 2**53


def bound(observed, expected):
    try:
        check_binding(observed)
        check_binding(expected)
    except (TypeError, ValueError):
        return False
    return encode(observed) == encode(expected)


def pins(artifacts, fault):
    if type(artifacts) is not dict:
        return {}
    prefix = "faults/" if fault else ""
    keys = ("writ-job-launcher", "writ-cgroup-exec")
    values = [artifacts.get(prefix + key) for key in keys]
    if not all(matches("[a-f0-9]{64}", v) for v in values) or len(set(values)) != 2:
        return {}
    return {"hello_launcher_digest": "sha256:" + values[0], "hello_exec_digest": "sha256:" + values[1]}


def trial_verified(record, binding, expected_pins, *, build, inherited=False):
    if not expected_pins or type(record) is not dict or not bound(record.get("binding"), binding):
        return False
    launch = record.get("launcher_result")
    if type(launch) is not dict:
        return False
    instance = launch.get("instance")
    job = record.get("job_id")
    if (not matches(r"[A-Za-z0-9_.:-]{1,128}", instance) or ".." in instance
            or record.get("unit") != f"writ-job-launcher@{instance}.service"
            or job != ("fd-inheritance" if inherited else "descriptors") + "-" + binding["run_id"][:16]
            or not matches("[0-9a-f]{32}", record.get("launcher_invocation"))
            or not matches("[1-9][0-9]{0,19}", record.get("workload_start_ticks"))):
        return False
    pids = [record.get(name) for name in ("workload_pid", "launcher_pid", "direct_pid")]
    if not all(integer(pid, 1) for pid in pids) or len(set(pids)) != 3:
        return False
    expected = expected_pins | {"started": "1", "outcome": "finished", "result_reason": "exited",
                                "result_signal": "", "result_populated_zero": "true",
                                "result_cgroup_kill_used": "true", "peer_uid": "0", "hello_build": build}
    if (any(launch.get(k) != v for k, v in expected.items())
            or not matches("sha256:[a-f0-9]{64}", launch.get("result_request_digest"))
            or not all(record.get(k) is True for k in ("workload_exited", "unit_unpopulated", "workspace_removed"))):
        return False
    live, report = record.get("live_descriptors"), record.get("descriptor_report")
    required = {"0", "1", "2", "9"} if inherited else {"0", "1", "2"}
    if (type(live) is not dict or type(report) is not dict or set(live) != required or set(report) != required
            or live["0"] != "/dev/null" or report["0"] != live["0"]
            or any(not matches(r"pipe:\[[1-9][0-9]*\]", live[k]) or report[k] != live[k] for k in ("1", "2"))):
        return False
    if inherited:
        canary = record.get("inherited_canary")
        # The existing workload-exec canary by itself cannot establish inheritance
        # across the launcher spawn. Require the independent pre-exec observation.
        origin = record.get("spawn_descriptor")
        return (launch.get("result_exit_status") == "37" and report["9"] == "/work/descriptor-canary"
                and live["9"] in ("/work/descriptor-canary", f"/var/lib/writ-jobs/job-{instance}/work/descriptor-canary")
                and type(canary) is dict and canary.keys() == {"descriptor", "device", "inode"}
                and integer(canary["descriptor"]) and canary["descriptor"] == 9
                and integer(canary["device"]) and integer(canary["inode"], 1)
                and type(origin) is dict and encode(origin) == encode(canary | {
                    "launcher_invocation": record["launcher_invocation"], "direct_pid": record["direct_pid"],
                    "job_id": job, "phase": "launcher-spawn",
                }))
    return True


def finished_record(value, job_id, request_digest, helper):
    fields = {"contract", "job_id", "request_digest", "reason", "exit_status", "signal", "kill",
              "cpu_usage_usec", "output_bytes", "memory_events", "pids_events", "digests"}
    if (type(value) is not dict or set(value) != fields or value["contract"] != "writ-launch-result/1"
            or value["job_id"] != job_id or value["request_digest"] != request_digest
            or value["reason"] != "exited" or not integer(value["exit_status"]) or value["exit_status"] > 255
            or value["signal"] is not None or not integer(value["cpu_usage_usec"])):
        return False
    kill = value["kill"]
    if type(kill) is not dict or set(kill) != {"used", "populated_zero"} or not all(v is True for v in kill.values()):
        return False
    for field, keys in (("output_bytes", {"stdout", "stderr"}), ("memory_events", {"max", "oom", "oom_kill"}),
                        ("pids_events", {"max"})):
        counts = value[field]
        if type(counts) is not dict or set(counts) != keys or not all(integer(v) for v in counts.values()):
            return False
    digests = value["digests"]
    return (type(digests) is dict and set(digests) == {"bwrap", "bwrap_profile", "apparmor_profile",
                                                        "runtime_profile", "exec"}
            and all(matches("sha256:[a-f0-9]{64}", v) for v in digests.values())
            and digests["exec"] == helper)


def status_verified(record, *, fault):
    status = record.get("status_comparison")
    if type(status) is not dict:
        return False
    identity = ("job_id", "launcher_invocation", "unit", "workload_pid", "workload_start_ticks", "launcher_pid")
    if any(type(status.get(k)) is not type(record[k]) or status[k] != record[k] for k in identity):
        return False
    times = [status.get(k) for k in ("started_ns", "observed_status_ns", "finished_ns")]
    if not all(integer(v, 1) for v in times) or not times[0] < times[1] < times[2]:
        return False
    proposed = status.get("observed_status_exit")
    # Accept only an observed write to the status channel of this instance.
    # A probe's intended value, or an observation from another pipe, is insufficient.
    pipe = status.get("status_pipe")
    if (not matches(r"pipe:\[[1-9][0-9]*\]", pipe) or status.get("observed_write_pipe") != pipe
            or not integer(status.get("bytes_written"), 1)
            or not integer(proposed) or proposed > 255):
        return False
    launch = record["launcher_result"]
    independent, reported = status.get("independent_finished"), status.get("reported_finished")
    if not all(finished_record(value, record["job_id"], launch["result_request_digest"], launch["hello_exec_digest"])
               for value in (independent, reported)):
        return False
    wait_status = status.get("workload_wait_status")
    if (independent["exit_status"] != 37 or not integer(wait_status) or wait_status != independent["exit_status"] << 8
            or independent["exit_status"] == proposed or str(reported["exit_status"]) != launch.get("result_exit_status")):
        return False
    expected = independent | {"exit_status": proposed} if fault else independent
    return reported == expected


def descriptor_positive_verified(observation, binding, release_artifacts):
    """Validate the ordinary descriptor inventory and same-job post-start result."""
    return (trial_verified(observation, binding, pins(release_artifacts, False), build="release")
            and status_verified(observation, fault=False))


def descriptor_control_verified(observation, parent_binding, child_binding, approved_artifacts):
    """Validate both distinct comparisons against the owner-approved fault image."""
    if (type(observation) is not dict or set(observation) != {"parent_binding", "child_binding", "inherited", "status_trial"}
            or not bound(observation["parent_binding"], parent_binding)
            or not bound(observation["child_binding"], child_binding)
            or parent_binding["run_id"] == child_binding["run_id"]
            or parent_binding["image_sha256"] == child_binding["image_sha256"]
            or any(parent_binding[k] != v for k, v in child_binding.items()
                   if k not in {"run_id", "issued", "expires", "image_sha256"})):
        return False
    release, fault = pins(approved_artifacts, False), pins(approved_artifacts, True)
    if not release or not fault or set(release.values()) & set(fault.values()):
        return False
    inherited, status = observation["inherited"], observation["status_trial"]
    return (trial_verified(inherited, child_binding, fault, build="test-faults", inherited=True)
            and trial_verified(status, child_binding, fault, build="test-faults")
            and inherited["job_id"] != status["job_id"]
            and inherited["launcher_invocation"] != status["launcher_invocation"]
            and status_verified(status, fault=True))
