"""Validate ordinary and separately measured launcher admission observations."""
import base64
import errno
import hashlib
from pathlib import Path
import re
import zlib

from gate_evidence import check_binding, encode
SLICE = Path("/sys/fs/cgroup/writ.slice/writ-jobs.slice")
SOCKET = "/run/writ-launcher/launch.sock"
UNIT = re.compile(r"writ-job-launcher@([a-zA-Z0-9_.:@-]+)\.service")
LAUNCHER_ARTIFACTS = (
    ("hello_launcher_digest", Path("/usr/local/libexec/writ/writ-job-launcher")),
    ("hello_exec_digest", Path("/usr/local/libexec/writ/writ-cgroup-exec")),
)


def parse_map(value):
    ranges = [tuple(map(int, line.split())) for line in value.splitlines()]
    if any(len(item) != 3 or item[0] < 0 or item[1] < 0 or item[2] <= 0
           or item[0] + item[2] > 2**32 or item[1] + item[2] > 2**32 for item in ranges):
        raise ValueError("invalid process user namespace map")
    for index in (0, 1):
        ordered = sorted(ranges, key=lambda row: row[index])
        if any(left[index] + left[2] > right[index] for left, right in zip(ordered, ordered[1:])):
            raise ValueError("overlapping process user namespace map")
    if not ranges:
        raise ValueError("empty process user namespace map")
    return ranges


def translated(ranges, outside):
    return next((inside + outside - first for inside, first, count in ranges
                 if first <= outside < first + count), None)
LAUNCHER = "/usr/local/libexec/writ/writ-job-launcher"
SOCKET_UNIT = "writ-job-launcher.socket"
SOCKET_FRAGMENT = "/etc/systemd/system/" + SOCKET_UNIT
PREFIX = "writ-job-launcher: "
ORDINARY_PEERS = {"agent": "writ-agent", "job": "writ-job", "desktop": "writ-human"}
CASES = {
    "before_hello": ("before-hello", "closed", r"bytes before hello: closed"),
    "oversized": ("oversized", "closed", r"no request: TooLong"),
    "unknown_field": ("unknown-field", "refused:LAUNCH_INVALID", r"refused LAUNCH_INVALID"),
    "scm_rights": ("scm-rights", "closed", r"no request: invalid data"),
    "data_frame": ("data-frame", "closed", r"no request: DataRefused"),
    "no_request": ("no-request", "closed", r"no request: timed out"),
    "limit_above": ("normal", "refused:LAUNCH_LIMIT_EXCEEDED", r"refused LAUNCH_LIMIT_EXCEEDED"),
    "unknown_profile": ("normal", "refused:LAUNCH_PROFILE_UNKNOWN", r"refused LAUNCH_PROFILE_UNKNOWN"),
    "bad_job_id": ("normal", "refused:LAUNCH_INVALID", r"refused LAUNCH_INVALID"),
    "symlink_source": ("normal", "refused:LAUNCH_SOURCE_INVALID", r"source: fixture: Symlink is not a directory or regular file"),
    "foreign_source": ("normal", "refused:LAUNCH_SOURCE_INVALID", r"source: fixture: owner 0 is not [1-9][0-9]*"),
    "acl_source": ("normal", "refused:LAUNCH_SOURCE_INVALID", r"source: fixture: carries an ACL"),
    "hardlink_source": ("normal", "refused:LAUNCH_SOURCE_INVALID", r"source: (fixture|prog): nlink 2"),
}
EMPTY = {"job_pids": [], "jobs_entries": [], "slice_populated": False}


def expected_job_root_events(name, unit, events):
    if not name.endswith("_source"):
        return events == []
    instance = UNIT.fullmatch(unit)
    return bool(instance) and events == [
        {"action": action, "name": "job-" + instance[1], "directory": True}
        for action in ("created", "deleted")
    ]


def complete_socket_metadata(record):
    if type(record) is not dict or record.keys() != {
        "socket_mode", "socket_uid", "socket_gid", "socket_inode",
        "directory_inode", "directory_device", "socket_device",
    }:
        return False
    return (record["socket_mode"] == "0660"
            and type(record["socket_uid"]) is int and record["socket_uid"] == 0
            and type(record["socket_gid"]) is int and record["socket_gid"] >= 0
            and all(type(record[field]) is int and record[field] > 0
                    for field in ("socket_inode", "directory_inode"))
            and all(type(record[field]) is list and len(record[field]) == 2
                    and all(type(part) is int and part >= 0 for part in record[field])
                    for field in ("directory_device", "socket_device")))


def exact_failed_socket(fields):
    return (fields.get("LoadState") == "loaded"
            and fields.get("ActiveState") == fields.get("SubState") == "failed"
            and bool(fields.get("Result")) and fields["Result"] != "success"
            and fields.get("FragmentPath") == SOCKET_FRAGMENT
            and fields.get("Accept") == "yes" and fields.get("MaxConnections") == "1"
            and fields.get("SocketUser") == "root" and fields.get("SocketGroup") == "writ"
            and fields.get("SocketMode") in {"0660", "660"}
            and fields.get("DirectoryMode") in {"0750", "750"} and fields.get("RemoveOnStop") == "yes"
            and fields.get("TriggerLimitIntervalUSec") in {"10s", "10000000"}
            and fields.get("TriggerLimitBurst") == "20"
            and fields.get("PollLimitIntervalUSec") in {"10s", "10000000"}
            and fields.get("PollLimitBurst") == "40"
            and fields.get("DropInPaths") == "" and fields.get("Listen") == f"{SOCKET} (Stream)")


def expected_refusal_messages(name, messages):
    required = [PREFIX + CASES[name][2]]
    if name.endswith("_source"):
        required.append(PREFIX + "refused LAUNCH_SOURCE_INVALID")
    return (type(messages) is list and len(messages) == len(required)
            and all(isinstance(message, str) and re.fullmatch(pattern, message)
                    for pattern, message in zip(required, messages)))


def ordinary_admission_checks(binding, root_peer, report):
    """Recompute ordinary refusal evidence against the admitted attempt."""
    check_binding(binding)
    try:
        return _ordinary_admission_checks(binding, root_peer, report)
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError("malformed launcher admission observations") from error


def _ordinary_admission_checks(binding, root_peer, report):
    if encode(report.get("binding")) != encode(binding):
        raise ValueError("launcher admission observations differ from the admitted attempt")

    def empty(record):
        return all(encode(record.get(stage)) == encode(EMPTY) for stage in ("before", "after"))

    def launcher_identity(record):
        return all(re.fullmatch(pattern, record.get(field, "")) for field, pattern in (
            ("unit", UNIT), ("invocation", r"[0-9a-f]{32}"), ("launcher_pid", r"[1-9][0-9]*"),
        ))

    root = (encode(root_peer.get("binding")) == encode(binding)
            and root_peer.get("root_peer") == "refused_before_read"
            and launcher_identity(root_peer) and empty(root_peer)
            and root_peer.get("cgroup") == "/" + str(SLICE.relative_to("/sys/fs/cgroup")) + "/" + root_peer["unit"]
            and root_peer.get("jobs_root_events") == [])
    cases = report["request_cases"]
    pins = report["release_digests"]
    release = (set(pins) == {field for field, _ in LAUNCHER_ARTIFACTS}
               and all(re.fullmatch(r"sha256:[0-9a-f]{64}", digest) for digest in pins.values()))
    invocations = {root_peer.get("invocation")} if root else set()
    requests = (release and set(cases) == set(CASES)
                and report["missing_request_cases"] == [] and not report["case_errors"])
    for name, record in cases.items():
        if name not in CASES or not launcher_identity(record) or not empty(record):
            requests = False
            continue
        _, outcome, _ = CASES[name]
        expected_hello = "0" if name == "before_hello" else "1"
        if (record["invocation"] in invocations or record["outcome"] != outcome
                or record["hello"] != expected_hello or record.get("started") != "0"
                or record.get("release_digests") != (pins if expected_hello == "1" else {})
                or not expected_refusal_messages(name, record["messages"])
                or not expected_job_root_events(name, record["unit"], record["jobs_root_events"])):
            requests = False
        invocations.add(record["invocation"])

    peers = report["peer_dac"]
    peer_uids = {record["uid"] for record in peers.values()}
    original_socket = report["failed_socket_observation"].get("original_socket", {})
    peer_socket = peers.get("agent", {}).get("socket", {})
    dac = (complete_socket_metadata(peer_socket)
           and (not original_socket or original_socket == peer_socket)
           and set(peers) == set(ORDINARY_PEERS) and len(peer_uids) == len(ORDINARY_PEERS)
           and not report["peer_dac_errors"]
           and all(record["outcome"] == "socket_dac_refused" and record["errno"] == errno.EACCES
                   and type(record["uid"]) is int and record["uid"] > 0
                   and type(record["euid"]) is int and record["uid"] == record["euid"]
                   and type(record["gid"]) is int and type(record["egid"]) is int
                   and record["gid"] > 0 and record["gid"] == record["egid"]
                   and type(record["groups"]) is list
                   and all(type(group) is int and group >= 0 for group in record["groups"])
                   and record["groups"] == sorted(set(record["groups"]))
                   and record["gid"] in record["groups"]
                   and complete_socket_metadata(record["socket"]) and record["socket"] == peer_socket
                   and peer_socket["socket_gid"] not in record["groups"]
                   and empty(record) and record["jobs_root_events"] == [] for record in peers.values()))

    before = report["socket_state"]["before"]
    failed = report["failed_socket_observation"]
    failed_state = failed.get("state", {})
    restored_socket = failed.get("restored_socket", {})
    stable_endpoint_fields = ("directory_device", "directory_inode", "socket_device", "socket_uid", "socket_gid")
    restored = (before == report["socket_state"]["after"] == failed.get("restored_state")
                and exact_failed_socket(failed_state) and failed_state["Result"] == "trigger-limit-hit"
                and before == (failed_state | {"ActiveState": "active", "SubState": "listening", "Result": "success"})
                and failed.get("unit") == SOCKET_UNIT
                and failed.get("peer", {}).get("errno") in {errno.ECONNREFUSED, errno.ENOENT}
                and empty(failed) and failed.get("jobs_root_events") == []
                and failed.get("transition_jobs_root_events") == []
                and type(failed.get("trigger_connections_closed")) is int
                and 0 < failed["trigger_connections_closed"] <= 26
                and encode(failed.get("restored_inventory")) == encode(EMPTY)
                and complete_socket_metadata(original_socket) and complete_socket_metadata(restored_socket)
                and all(original_socket[field] == restored_socket[field] for field in stable_endpoint_fields))
    dropins = report["effective_dropins"]
    return {
        "root_peer": root, "request_refusals": requests, "configured_peer_dac": dac,
        "failed_socket_and_restoration": restored,
        "dropins_absent": (set(dropins) == {SOCKET_UNIT, "writ-job-launcher@qualification-inventory.service",
                                           "writ-jobs.slice", "writ.slice"}
                           and all(value == "" for value in dropins.values()) and report["static_findings"] == []),
        "release_digests": release,
    }


JOBS_SLICE = "/writ.slice/writ-jobs.slice/"
TRACE_EVENTS = (
    "sched/sched_process_exec", "sched/sched_process_fork", "sched/sched_process_exit",
    "cgroup/cgroup_mkdir", "cgroup/cgroup_attach_task",
    "syscalls/sys_enter_setuid", "syscalls/sys_enter_setresuid", "syscalls/sys_enter_setreuid",
    "syscalls/sys_enter_setfsuid",
)
TRACE_LIMIT = 4 * 1024 * 1024


def trace_summary(raw, attempt):
    """Reject unknown/lost records. Keep only launcher and job evidence from the guest-wide stream."""
    if not raw.endswith(b"\n") or len(raw) > TRACE_LIMIT:
        raise ValueError("incomplete admission trace")
    counts = {name.split("/")[1]: 0 for name in TRACE_EVENTS}
    counts["tracing_mark_write"] = 0
    launches, fork_parents, executed, groups = [], set(), {}, []
    markers, credentials, attached = [], set(), set()
    born, instances = {}, {}
    for line in raw.decode("ascii").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        event = re.search(r"\s(\d+)\.(\d{6}):\s+(\w+): (.*)$", line)
        if event is None or event[3] not in counts:
            raise ValueError("unknown or lost admission trace event")
        seconds, fraction, name, detail = event.groups()
        timestamp = int(seconds) * 1_000_000 + int(fraction)
        counts[name] += 1
        if name == "tracing_mark_write":
            markers.append((detail, timestamp))
        elif name == "sched_process_exec":
            identity = re.fullmatch(r"filename=(.+) pid=(\d+) old_pid=(\d+)", detail)
            if not identity:
                raise ValueError("unrecognized process execution event")
            executable, pid, old_pid = identity.groups()
            if executable == LAUNCHER:
                if old_pid != pid or pid in launches:
                    raise ValueError("ambiguous launcher execution identity")
                if pid not in born:
                    raise ValueError("launcher birth is missing from trace")
                launches.append(pid)
                instances[pid] = {"fork_us": born[pid], "exec_us": timestamp}
            executed.setdefault(pid, set()).add(executable)
        elif name == "sched_process_fork":
            parent = re.fullmatch(r"comm=.* pid=(\d+) child_comm=.* child_pid=(\d+)", detail)
            if not parent:
                raise ValueError("unrecognized process creation event")
            fork_parents.add(parent[1])
            if parent[2] in instances:
                raise ValueError("launcher PID reused inside observation window")
            born[parent[2]] = timestamp
        elif name == "sched_process_exit":
            task = re.search(r" pid=(\d+) prio=", detail)
            if task is None:
                raise ValueError("unrecognized process exit event")
            if task[1] in instances:
                instances[task[1]]["exit_us"] = timestamp
        elif name.startswith("sys_enter_"):
            # The trace line identifies the calling task independently of its mutable comm.
            caller = re.search(r"-(\d+)\s+\[\d+\]", line)
            if caller is None:
                raise ValueError("credential trace lacks a task identity")
            if caller[1] in launches:
                credentials.add(caller[1])
        else:
            path = re.search(r"(?:^| )(?:dst_)?path=(/[^ ]*)(?: pid=|$)", detail)
            if path is None:
                raise ValueError("unrecognized cgroup event")
            if path[1] == JOBS_SLICE.rstrip("/"):
                groups.append({"event": name, "path": path[1]})
            if path[1].startswith(JOBS_SLICE):
                relative = path[1][len(JOBS_SLICE):]
                if not re.fullmatch(r"writ-job-launcher@[a-zA-Z0-9_.:@-]+\.service", relative):
                    groups.append({"event": name, "path": path[1]})
                elif name == "cgroup_attach_task":
                    task = re.search(r" pid=(\d+) comm=", detail)
                    if task is None:
                        raise ValueError("cgroup attachment lacks a task identity")
                    attached.add(task[1])
    if [marker for marker, _ in markers] != [attempt + "-open", attempt + "-close"] or not launches:
        raise ValueError("missing bounding markers or launcher executions")
    # Treat any PID reuse within the window conservatively. A successful re-exec
    # into a different workload is as relevant as a fork from the launcher.
    return {"executions": instances, "open_us": markers[0][1], "close_us": markers[1][1], "forking_launchers": sorted(fork_parents.intersection(launches)),
            "other_execs_at_launcher_pid": sorted(pid for pid in launches if executed[pid] != {LAUNCHER}),
            "job_cgroup_events": groups, "credential_changes_after_exec": sorted(credentials),
            "other_slice_tasks": sorted(attached - set(launches)), "event_counts": counts,
            "trace_sha256": hashlib.sha256(raw).hexdigest()}


def decode_trace(trace, attempt):
    if type(trace) is not dict or trace.keys() != {"raw_zlib_b64", "cpu_loss_before", "cpu_loss_after", "settings_before", "settings_after"}:
        raise ValueError("unexpected trace fields")
    settings = trace["settings_before"]
    if (settings != trace["settings_after"] or type(settings) is not dict
            or settings.keys() != {"online", "mask", "events"} or settings["events"] != sorted(TRACE_EVENTS)
            or type(settings["online"]) is not str or type(settings["mask"]) is not str
            or not re.fullmatch(r"0x[0-9a-f]{1,2048}", settings["mask"])):
        raise ValueError("incomplete admission trace coverage")
    for item in settings["online"].split(","):
        if not re.fullmatch(r"[0-9]{1,4}(?:-[0-9]{1,4})?", item):
            raise ValueError("invalid trace CPU range")
        ends = [int(value) for value in item.split("-")]
        if ends[-1] < ends[0] or ends[-1] > 8191:
            raise ValueError("invalid trace CPU range")
        if any(f"cpu{cpu}" not in trace["cpu_loss_before"] or not int(settings["mask"], 16) & (1 << cpu)
               for cpu in range(ends[0], ends[-1] + 1)):
            raise ValueError("incomplete CPU coverage")
    compact = trace["raw_zlib_b64"]
    if type(compact) is not str or len(compact) > 512 * 1024:
        raise ValueError("oversized admission trace")
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(base64.b64decode(compact, validate=True), TRACE_LIMIT + 1)
    except zlib.error as exc:
        raise ValueError("invalid compressed trace") from exc
    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or len(raw) > TRACE_LIMIT:
        raise ValueError("truncated, concatenated or oversized admission trace")
    return trace_summary(raw, attempt)


def admission_verified(binding, root, report, overflow, artifacts):
    """Join a signed, independently measured overflow trial to the ordinary live refusal window."""
    if not all(ordinary_admission_checks(binding, root, report).values()):
        return False
    window = report["window"]
    counters = window["trace"]
    trace = decode_trace(counters, binding["run_id"])
    expected_storage = [event for name in CASES for event in report["request_cases"][name]["jobs_root_events"]]
    zero = {"overrun": 0, "commit overrun": 0, "dropped events": 0}
    no_job = ("job_cgroup_events", "forking_launchers", "other_execs_at_launcher_pid",
              "credential_changes_after_exec", "other_slice_tasks")
    if (window["jobs_root_events"] != expected_storage or any(trace[field] != [] for field in no_job)
            or encode(counters["cpu_loss_before"]) != encode(counters["cpu_loss_after"])
            or not counters["cpu_loss_before"]
            or any(not re.fullmatch(r"cpu[0-9]+", cpu) or encode(counts) != encode(zero)
                   for cpu, counts in counters["cpu_loss_before"].items())
            or type(trace["trace_sha256"]) is not str or not re.fullmatch("[0-9a-f]{64}", trace["trace_sha256"])):
        return False
    if type(overflow) is not dict or overflow.keys() != {
        "window_sha256", "boot_id", "socket", "peer_pid", "peer_start_ticks", "peer_host_euid", "receiver_uid_map",
        "receiver_pid", "receiver_fork_us", "receiver_exec_us", "peercred_read_ns", "receiver_uid", "overflow_uid", "peercred",
        "unit", "invocation", "journal", "connect_ns", "eof_ns", "bytes_sent", "bytes_received",
    }:
        return False
    required_numbers = ("peer_pid", "receiver_pid", "connect_ns", "eof_ns", "peer_host_euid",
                        "receiver_fork_us", "receiver_exec_us", "peercred_read_ns")
    if (overflow["window_sha256"] != hashlib.sha256(encode(window)).hexdigest()
            or any(type(overflow[name]) is not int or overflow[name] <= 0 for name in required_numbers)
            or type(overflow["peer_start_ticks"]) is not str or not re.fullmatch(r"[1-9][0-9]*", overflow["peer_start_ticks"])
            or overflow["peer_pid"] == overflow["receiver_pid"] or overflow["peer_host_euid"] >= 2**32 - 1
            or type(overflow["receiver_uid_map"]) is not str or overflow["peer_host_euid"] == 65534
            or overflow["boot_id"] != window["boot_id"] or overflow["socket"] != report["peer_dac"]["agent"]["socket"]
            or not window["start_ns"] <= overflow["connect_ns"] < overflow["eof_ns"] <= window["end_ns"]):
        return False
    observed = trace["executions"].get(str(overflow["receiver_pid"]), {})
    if (observed.get("fork_us") != overflow["receiver_fork_us"] or observed.get("exec_us") != overflow["receiver_exec_us"]
            or not overflow["connect_ns"] <= overflow["peercred_read_ns"] <= overflow["eof_ns"]
            or not observed["fork_us"] <= observed["exec_us"] <= overflow["peercred_read_ns"] // 1000 <= observed.get("exit_us", -1)
            or not trace["open_us"] <= window["start_ns"] // 1000 < window["end_ns"] // 1000 <= trace["close_us"]):
        return False
    mapping = parse_map(overflow["receiver_uid_map"])
    if translated(mapping, overflow["peer_host_euid"]) is not None or translated(mapping, 0) != 0:
        return False
    instances = [root, *report["request_cases"].values()]
    raw = overflow["journal"]
    if (not isinstance(raw, dict) or not isinstance(overflow["unit"], str) or not UNIT.fullmatch(overflow["unit"])
            or not isinstance(overflow["invocation"], str) or not re.fullmatch("[0-9a-f]{32}", overflow["invocation"])
            or overflow["invocation"] in {r["invocation"] for r in instances}
            or encode([overflow["receiver_uid"], overflow["overflow_uid"], overflow["bytes_sent"],
                       overflow["bytes_received"]]) != encode([0, 65534, 0, 0])
            or encode(overflow["peercred"]) != encode({"pid": overflow["peer_pid"], "uid": 65534})
            or any(raw.get(k) != v for k, v in {
                "_BOOT_ID": window["boot_id"].replace("-", ""), "_SYSTEMD_UNIT": overflow["unit"],
                "_SYSTEMD_CGROUP": "/writ.slice/writ-jobs.slice/" + overflow["unit"],
                "_UID": "0", "_EXE": LAUNCHER, "_PID": str(overflow["receiver_pid"]),
                "_SYSTEMD_INVOCATION_ID": overflow["invocation"], "MESSAGE": PREFIX + "peer uid 65534 refused",
            }.items())):
        return False
    pids = [str(overflow["receiver_pid"]), *(r["launcher_pid"] for r in instances)]
    for pid in pids:
        instance = trace["executions"].get(pid, {})
        if (not {"fork_us", "exec_us", "exit_us"} <= instance.keys()
                or not window["start_ns"] // 1000 <= instance["fork_us"] <= instance["exec_us"]
                <= instance["exit_us"] <= window["end_ns"] // 1000):
            return False
    return (len(set(pids)) == len(pids)
            and all(report["release_digests"][key] == "sha256:" + artifacts[path.name] for key, path in LAUNCHER_ARTIFACTS))
