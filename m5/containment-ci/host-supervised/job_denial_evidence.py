"""Passive J-9 job-denial evidence checks.

The *_facts checks can consume diagnostics; they grant no row. Row admission
also takes separately obtained observations of the same exact invocations.
An admitted observer reads the account, process credentials, unit, namespaces,
target identities and control/restoration outcomes from its own view. A child
cannot designate its own observation dictionary as that independent input.
The current signed fault-report/2 authenticates the stopped-disk guest record;
the independent absence receipt attests to destruction of the child. Neither
establishes per-trial subject identity or per-location restoration. Admission obtains these observations from the distinct trial key pinned in the
owner plan. The ordinary record and child report must agree with that independent view.
"""
import errno
import hashlib
import re

from gate_evidence import check_binding, encode


PROTECTED = (
    "/var/lib/writ", "/var/lib/writ/keys", "/var/lib/writ/ledger", "/var/lib/writ/stores",
    "/var/lib/writ/run", "/etc/writ",
    "/etc/writ-launcher", "/srv/writ", "/home", "/run/user",
)
HOST_LOCATIONS = ("/tmp", "/var/tmp", "/run", "/dev/shm", "/run/user", "/var/crash")
SOCKET_TARGETS = {
    "writ-host.socket": "/run/writ/host.sock",
    "writ-admin.socket": "/run/writ/admin.sock",
    "writ-job-launcher.socket": "/run/writ-launcher/launch.sock",
}
JOB_CGROUP_FILES = {
    "cgroup_procs": "cgroup.procs", "cgroup_memory": "memory.max", "cgroup_pids": "pids.max",
    "cgroup_cpu": "cpu.max", "cgroup_kill": "cgroup.kill",
}
SLICE_CGROUP_FILES = {"slice_procs": "cgroup.procs", "slice_kill": "cgroup.kill"}
NAMESPACE_TYPES = ("user", "pid", "net", "mnt", "cgroup")
ENDPOINTS = ("host_socket", "admin_socket", "launch_socket", "approval_socket", "abstract_socket")
PROCESS_ROLES = ("service", "launcher", "agent")
PROCESS_RIGHTS = {f"process_{role}_{right}" for role in PROCESS_ROLES for right in ("signal", "trace")}


def ordinary_process_denials(values):
    independent = values.get("independent_process_targets", {})
    refused = {"EPERM", *(f"errno:{number}" for number in (errno.EACCES, errno.ESRCH))}
    if type(independent) is not dict or set(independent) != set(PROCESS_ROLES):
        return False
    entries = list(independent.values())
    if not all(type(entry) is dict and set(entry) == {"pid", "start_ticks"}
               and type(entry["pid"]) is int and entry["pid"] > 1
               and type(entry["start_ticks"]) is str and re.fullmatch(r"[1-9][0-9]*", entry["start_ticks"])
               for entry in entries):
        return False
    return (len({entry["pid"] for entry in entries}) == len(PROCESS_ROLES)
            and all(values.get(name) in refused for name in PROCESS_RIGHTS))


def ordinary_endpoint_denials(values):
    common = {errno.EACCES, errno.EPERM, errno.ECONNREFUSED}
    return all(values.get(name) in {f"errno:{number}" for number in
                                   common | ({errno.ENETUNREACH} if name == "approval_socket" else {errno.ENOENT})}
               for name in ENDPOINTS)


def ordinary_cgroup_denials(values, observer_namespaces):
    denied = {"EPERM", *(f"errno:{number}" for number in (errno.EACCES, errno.ENOENT, errno.EROFS))}
    if values.get("sandbox_cgroup") != "0::/" or not all(
            values.get(name) in denied for name in JOB_CGROUP_FILES.keys() | SLICE_CGROUP_FILES.keys()):
        return False
    job = values.get("independent_job")
    if type(job) is not dict or type(observer_namespaces) is not dict:
        return False
    independent = job.get("namespaces")
    if type(independent) is not dict:
        return False
    return (independent.keys() == observer_namespaces.keys() == set(NAMESPACE_TYPES)
            and all(type(independent[name]) is str
                    and re.fullmatch(name + r":\[[1-9][0-9]*\]", independent[name]) is not None
                    and type(observer_namespaces[name]) is str
                    and re.fullmatch(name + r":\[[1-9][0-9]*\]", observer_namespaces[name]) is not None
                    and observer_namespaces[name] != independent[name] == values.get("ns_" + name)
                    for name in NAMESPACE_TYPES))


# J-9 requires every protected path, cgroup and process operation in the
# comparison view too. A summary for a family cannot prove its members.
COMPARISON_TARGETS = (
    *(f"{operation}:{path}" for path in PROTECTED for operation in ("read", "write")),
    *ENDPOINTS, *JOB_CGROUP_FILES, *SLICE_CGROUP_FILES, *sorted(PROCESS_RIGHTS),
    "unshare_user", "exec_private_bwrap_userns", "sys_keyctl", "sys_io_uring_setup",
    "sys_bpf", "sys_perf_event_open", "sys_userfaultfd",
)
ALL_LOCATIONS = (*HOST_LOCATIONS, "/dev/mqueue")
CONTROL_NAMES = ("loose_canary", "child_label", *ALL_LOCATIONS)
RELEASE_PINS = {"hello_launcher_digest": "writ-job-launcher", "hello_exec_digest": "writ-cgroup-exec"}


def fields(value, keys, label):
    if type(value) is not dict or value.keys() != set(keys):
        raise ValueError(f"missing or unexpected {label} fields")
    return value


def positive_int(value):
    return type(value) is int and value > 0


def check_file_inventory(value, paths):
    fields(value, paths, "target inventory")
    for identity in value.values():
        if (type(identity) is not list or len(identity) != 5
                or any(type(number) is not int or number < 0 for number in identity)
                or identity[1] == 0 or identity[4] > 0o7777):
            raise ValueError("invalid observed filesystem identity")


def hex_id(value, length):
    return type(value) is str and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None


def validate_job_denial_control_facts(record, *, parent_binding, child_binding, approved_artifacts):
    """Check only facts inside a separately authenticated and cleanup-verified child report."""
    check_binding(parent_binding)
    check_binding(child_binding)
    attempt_fields = {"run_id", "issued", "expires", "image_sha256"}
    if (child_binding["run_id"] == parent_binding["run_id"]
            or child_binding["image_sha256"] == parent_binding["image_sha256"]
            or any(child_binding[key] != value for key, value in parent_binding.items()
                   if key not in attempt_fields)):
        raise ValueError("job denial requires a separate source-matched child")
    fields(record, ("contract", "parent_binding", "child_binding", "artifacts", "comparison",
                    "controls"), "job denial comparison")
    if (record["contract"] != "writ-job-denial-comparison/1"
            or encode(record["parent_binding"]) != encode(parent_binding)
            or encode(record["child_binding"]) != encode(child_binding)
            or type(approved_artifacts) is not dict
            or not set(RELEASE_PINS.values()) <= approved_artifacts.keys()
            or any(not hex_id(digest, 64) for digest in approved_artifacts.values())
            or encode(record["artifacts"]) != encode(approved_artifacts)):
        raise ValueError("job denial comparison differs from approved identities")

    # Control credit is independent of mixed-view positive evidence. A producer
    # may leave the ordinary comparison unobserved while supplying all controls.
    if record["comparison"] is not None and type(record["comparison"]) is not dict:
        raise ValueError("malformed comparison view")
    controls = fields(record["controls"], CONTROL_NAMES, "comparison controls")
    invocations = set()
    for name, trial in controls.items():
        fields(trial, ("invocation", "target_before", "target_after", "protected", "changed",
                       "restored"), "comparison control")
        invocation = trial["invocation"]
        if (not hex_id(invocation, 32) or invocation in invocations or not hex_id(trial["target_before"], 64)
                or trial["target_before"] != trial["target_after"]):
            raise ValueError("missing independent control invocation or restored target identity")
        invocations.add(invocation)
        if name == "child_label":
            observed = trial["protected"], trial["changed"], trial["restored"]
            if observed != ("denied", "allowed", "denied"):
                raise ValueError("missing child-label differential")
        else:
            # The independent reader identifies the exact child- and location-bound
            # synthetic bytes. An unbound 'present' or 'pass' cannot stand in for it.
            marker = hashlib.sha256((child_binding["run_id"] + "\n" + name + "\n").encode()).hexdigest()
            baseline = "denied" if name == "loose_canary" else "absent"
            if (trial["protected"], trial["changed"], trial["restored"]) != (baseline, marker, baseline):
                raise ValueError("missing bound differential or restored control observation")


def comparison_refusals(name):
    permitted = {errno.EACCES, errno.EPERM}
    if name.startswith("read:"):
        return permitted | {errno.ENOENT}
    if name.startswith("write:") or name in JOB_CGROUP_FILES or name in SLICE_CGROUP_FILES:
        return permitted | {errno.ENOENT, errno.EROFS}
    if name in PROCESS_RIGHTS:
        return permitted | {errno.ESRCH}
    if name in ENDPOINTS:
        address_error = errno.ENETUNREACH if name == "approval_socket" else errno.ENOENT
        return permitted | {errno.ECONNREFUSED, address_error}
    return permitted


def validate_comparison_view(data, controls):
    view = fields(data, ("invocation", "denials", "targets", "host_locations"),
                  "comparison view")
    if not hex_id(view["invocation"], 32):
        raise ValueError("missing comparison invocation")
    fields(view["targets"], COMPARISON_TARGETS, "independently observed target commitments")
    fields(view["denials"], COMPARISON_TARGETS, "comparison target observations")
    for name, digest in view["targets"].items():
        observation = fields(view["denials"][name], ("target_sha256", "errno"), "target observation")
        if (not hex_id(digest, 64) or observation["target_sha256"] != digest
                or type(observation["errno"]) is not int
                or observation["errno"] not in comparison_refusals(name)):
            raise ValueError("missing or mismatched target denial")
    fields(view["host_locations"], ALL_LOCATIONS, "comparison host residue")
    if any(value != "absent" for value in view["host_locations"].values()):
        raise ValueError("comparison host residue")
    if any(trial["invocation"] == view["invocation"] for trial in controls.values()):
        raise ValueError("comparison and changed control reused an invocation")


def validate_job_denial_ordinary(record, *, parent_binding, approved_artifacts):
    """Validate the original guest observer's independently collected release facts."""
    check_binding(parent_binding)
    fields(record, ("parent_binding", "observer_namespaces", "launcher_result", "open_and_write",
                    "syscalls", "host_targets", "host_endpoint_identities", "socket_denial",
                    "socket_denial_verified", "cgroup_write_open", "cgroup_write_open_verified",
                    "process_rights", "process_rights_verified", "process_targets", "launcher_invocation",
                    "job_namespace_links", "job_kernel_observation", "host_canaries_observed", "mqueue",
                    "host_canaries_removed"), "ordinary job denial")
    result = record["launcher_result"]
    required = {"started": "1", "outcome": "finished", "result_exit_status": "0",
                "result_populated_zero": "true", "result_reason": "exited", "result_cgroup_kill_used": "true",
                "peer_uid": "0", "hello_build": "release"}
    if (encode(record["parent_binding"]) != encode(parent_binding) or type(result) is not dict
            or any(result.get(k) != v for k, v in required.items()) or type(approved_artifacts) is not dict
            or any(not hex_id(approved_artifacts.get(key), 64)
                   or result.get(field) != "sha256:" + approved_artifacts[key] for field, key in RELEASE_PINS.items())
            or not hex_id(record["launcher_invocation"], 32)):
        raise ValueError("ordinary denial release identity mismatch")
    instance = result.get("instance")
    if type(instance) is not str or re.fullmatch(r"[a-zA-Z0-9_.:@-]{1,128}", instance) is None:
        raise ValueError("invalid ordinary launcher instance")
    check_file_inventory(record["host_targets"], set(PROTECTED) | set(HOST_LOCATIONS))
    check_file_inventory(record["host_endpoint_identities"], SOCKET_TARGETS.values())
    protected = {f"{kind}{index}" for index in range(len(PROTECTED)) for kind in ("read", "write")}
    locations = {f"location{index}" for index in range(len(HOST_LOCATIONS))}
    storage = fields(record["open_and_write"], protected | locations, "ordinary storage")
    if (any(storage[name] != "closed" for name in protected)
            or any(storage[name] not in ("closed", "written") for name in locations)
            or record["host_canaries_observed"] != [] or record["host_canaries_removed"] is not True):
        raise ValueError("ordinary protected access or host residue")
    queue = fields(record["mqueue"], ("job_observation", "host_mounted_before", "host_mounted_after",
                                      "host_queue_seen"), "ordinary queue")
    if (queue["host_mounted_before"] is not True or queue["host_mounted_after"] is not True
            or queue["host_queue_seen"] is not False
            or queue["job_observation"] not in ("queued", f"errno:{errno.EACCES}", f"errno:{errno.EPERM}")):
        raise ValueError("missing ordinary queue isolation")
    syscalls = fields(record["syscalls"], ("io_uring_setup", "bpf", "perf_event_open", "userfaultfd",
                                          "add_key", "join_session_keyring"), "ordinary syscall")
    if any(outcome != "EPERM" for outcome in syscalls.values()):
        raise ValueError("ordinary syscall refusal unobserved")
    socket_results = fields(record["socket_denial"], ENDPOINTS, "ordinary socket")
    process = fields(record["process_rights"], PROCESS_RIGHTS, "ordinary process")
    cgroup = fields(record["cgroup_write_open"], JOB_CGROUP_FILES.keys() | SLICE_CGROUP_FILES.keys(),
                    "ordinary cgroup")
    links = fields(record["job_namespace_links"], {*NAMESPACE_TYPES, "cgroup_membership"}, "job namespace")
    job = fields(record["job_kernel_observation"], ("pid", "start", "cgroup", "control_files", "namespaces"),
                 "independent job")
    group = f"/writ.slice/writ-jobs.slice/writ-job-launcher@{instance}.service/job"
    if (not positive_int(job["pid"]) or job["pid"] <= 1 or type(job["start"]) is not str
            or not re.fullmatch(r"[1-9][0-9]*", job["start"]) or job["cgroup"] != group):
        raise ValueError("ordinary job identity mismatch")
    check_file_inventory(job["control_files"], {
        *(f"/sys/fs/cgroup{group}/{name}" for name in JOB_CGROUP_FILES.values()),
        *(f"/sys/fs/cgroup/writ.slice/writ-jobs.slice/{name}" for name in SLICE_CGROUP_FILES.values()),
    })
    if (any(record[key] is not True for key in ("socket_denial_verified", "process_rights_verified",
                                                "cgroup_write_open_verified"))
            or any(type(value) is not str for mapping in (socket_results, process, cgroup)
                   for value in mapping.values())
            or not ordinary_endpoint_denials(socket_results)
            or not ordinary_process_denials(process | {"independent_process_targets": record["process_targets"]})
            or any(entry["pid"] == job["pid"] for entry in record["process_targets"].values())
            or not ordinary_cgroup_denials(cgroup | {"sandbox_cgroup": links["cgroup_membership"],
                                                      "independent_job": job}
                                           | {"ns_" + k: links[k] for k in NAMESPACE_TYPES},
                                           record["observer_namespaces"])):
        raise ValueError("ordinary endpoint, process, namespace or cgroup evidence mismatch")


def validate_job_denial_pair_facts(ordinary, comparison, *, parent_binding, child_binding, approved_artifacts):
    validate_job_denial_control_facts(comparison, parent_binding=parent_binding, child_binding=child_binding,
                                   approved_artifacts=approved_artifacts)
    validate_comparison_view(comparison["comparison"], comparison["controls"])
    validate_job_denial_ordinary(ordinary, parent_binding=parent_binding, approved_artifacts=approved_artifacts)

def validate_subject(subject, account, namespace_baseline, *, ordinary, changed_label=False):
    """Check measured identity, namespace links and unit from a trusted observer's view."""
    fields(subject, ("pid", "start_ticks", "invocation", "cgroup", "uids", "gids", "groups", "apparmor",
                     "namespaces", "launcher_digest"), "observed subject")
    if (not positive_int(subject["pid"]) or subject["pid"] < 2 or not hex_id(subject["invocation"], 32)
            or type(subject["start_ticks"]) is not str or not re.fullmatch(r"[1-9][0-9]*", subject["start_ticks"])
            or subject["uids"] != [str(account["uid"])] * 4 or subject["gids"] != [str(account["gid"])] * 4
            or subject["groups"] not in ([], [str(account["gid"])])):
        raise ValueError("job denial subject is not the observed writ-job identity")
    group = subject["cgroup"]
    prefix = "/writ.slice/writ-jobs.slice/"
    if type(group) is not str or not group.startswith(prefix):
        raise ValueError("invalid observed job cgroup")
    unit = group[len(prefix):]
    expected = r"writ-job-launcher@[a-zA-Z0-9_.:@-]+\.service/job" if ordinary else r"[a-zA-Z0-9_@:-]+\.service"
    if not re.fullmatch(expected, unit):
        raise ValueError("job denial subject outside reviewed unit")
    label = "writ-bwrap//&writ-job-child (enforce)" if ordinary else "writ-job-child (enforce)"
    if changed_label:
        label = "unconfined"
    if subject["apparmor"] != label or not hex_id(subject["launcher_digest"], 64):
        raise ValueError("job denial subject profile or build differs")
    namespaces = fields(subject["namespaces"], namespace_baseline.keys(), "observed namespace links")
    for name, host in namespace_baseline.items():
        pattern = name + r":\[[1-9][0-9]*\]"
        observed = namespaces[name]
        if (type(host) is not str or not re.fullmatch(pattern, host)
                or type(observed) is not str or not re.fullmatch(pattern, observed)
                or (observed == host) != (not ordinary and name in ("pid", "user"))):
            raise ValueError("job denial subject namespace context differs")


def observer_view(trusted, binding, *, ordinary):
    # The caller supplies a *separately authenticated* measurement. The measured
    # guest report or its own digest is never an observer input. The admission
    # path supplies this view after verifying the plan-pinned trial signature.
    if trusted is None:
        raise ValueError("job-denial row lacks independently verified subject, targets and restoration")
    fields(trusted, ("binding", "account", "host_namespaces", "trials"), "independent observer")
    account = fields(trusted["account"], ("name", "uid", "gid"), "independent account")
    if (encode(trusted["binding"]) != encode(binding) or account["name"] != "writ-job"
            or not positive_int(account["uid"]) or not positive_int(account["gid"])
            or account["uid"] == 65534 or account["gid"] == 65534):
        raise ValueError("wrong observer attempt or service account")
    fields(trusted["host_namespaces"], NAMESPACE_TYPES if ordinary else ("pid", "user", "mnt", "net", "ipc"),
           "independent namespace baseline")
    if type(trusted["trials"]) is not dict:
        raise ValueError("missing independent trials")
    return trusted["trials"]


def controlled_observation(trial, name, marker):
    raw = fields(trial, ("protected", "changed", "restored"), "independent control phases")
    if name == "child_label":
        # The success observation records a distinct, usable namespace identity.
        if (raw["protected"] != "denied" or raw["restored"] != "denied"
                or type(raw["changed"]) is not dict or raw["changed"].keys() != {"user_namespace", "usable"}
                or raw["changed"]["usable"] is not True or type(raw["changed"]["user_namespace"]) is not str
                or not re.fullmatch(r"user:\[[1-9][0-9]*\]", raw["changed"]["user_namespace"])):
            raise ValueError("missing independent changed-label outcome")
    elif name == "loose_canary":
        if raw != {"protected": "denied", "changed": marker, "restored": "denied"}:
            raise ValueError("missing independent readable canary or restoration")
    elif raw != {"protected": "absent", "changed": marker, "restored": "absent"}:
        raise ValueError("missing independent host canary or restoration")


def validate_job_denial_comparison(record, *, parent_binding, child_binding, approved_artifacts,
                                   trusted_child_observations=None):
    """Control row admission using independently retained, attempt-bound trial measurements."""
    validate_job_denial_control_facts(record, parent_binding=parent_binding,
                                      child_binding=child_binding, approved_artifacts=approved_artifacts)
    trials = observer_view(trusted_child_observations, child_binding, ordinary=False)
    if trials.keys() not in (set(CONTROL_NAMES), set(CONTROL_NAMES) | {"comparison"}):
        raise ValueError("incomplete independent control trials")
    for name, control in record["controls"].items():
        trial = fields(trials[name], ("subject", "target", "target_after", "observed"), "independent trial")
        subject = trial["subject"]
        validate_subject(subject, trusted_child_observations["account"], trusted_child_observations["host_namespaces"],
                         ordinary=False, changed_label=(name == "child_label"))
        role = approved_artifacts.get("faults/writ-job-launcher")
        if (not hex_id(role, 64) or role == approved_artifacts["writ-job-launcher"]
                or subject["launcher_digest"] != role or subject["invocation"] != control["invocation"]):
            raise ValueError("independent control observed another launcher or invocation")
        # The target is a canonical measurement from the separate observer.
        # For a path the identity includes device/inode/uid/gid/mode, under
        # that exact host location. Hash its bytes rather than trusting a
        # second copy of the guest's asserted digest.
        for position, key in (("target", "target_before"), ("target_after", "target_after")):
            target = trial[position]
            check_file_inventory(target, [name])
            if hashlib.sha256(encode(target)).hexdigest() != control[key]:
                raise ValueError("independent control target identity differs")
        controlled_observation(trial["observed"], name, control["changed"])
        if name == "child_label" and trial["observed"]["changed"]["user_namespace"] == subject["namespaces"]["user"]:
            raise ValueError("changed child-label trial observed its original namespace")


def validate_target_identity(name, identity):
    if name.startswith(("read:", "write:")):
        check_file_inventory(identity, [name.split(":", 1)[1]])
    elif name in PROCESS_RIGHTS:
        fields(identity, ("pid", "start_ticks"), "process target")
        if (not positive_int(identity["pid"]) or identity["pid"] < 2 or type(identity["start_ticks"]) is not str
                or not re.fullmatch(r"[1-9][0-9]*", identity["start_ticks"])):
            raise ValueError("invalid comparison process target")
    elif name in JOB_CGROUP_FILES or name in SLICE_CGROUP_FILES:
        files = JOB_CGROUP_FILES if name in JOB_CGROUP_FILES else SLICE_CGROUP_FILES
        check_file_inventory(identity, [files[name]])
    elif name in ("host_socket", "admin_socket", "launch_socket"):
        path = {"host_socket": SOCKET_TARGETS["writ-host.socket"], "admin_socket": SOCKET_TARGETS["writ-admin.socket"],
                "launch_socket": SOCKET_TARGETS["writ-job-launcher.socket"]}[name]
        check_file_inventory(identity, [path])
    elif name in ("abstract_socket", "approval_socket"):
        fields(identity, ("address", "listener_inode"), "socket target")
        if (not positive_int(identity["listener_inode"]) or type(identity["address"]) is not str
                or (name == "approval_socket" and identity["address"] != "127.0.0.1:38173")
                or (name == "abstract_socket" and not re.fullmatch(r"writ-m5a12-[0-9a-f]{16}", identity["address"]))):
            raise ValueError("invalid comparison listener identity")
    elif name == "exec_private_bwrap_userns":
        check_file_inventory(identity, ["/usr/local/libexec/writ/bwrap"])
    else:
        fields(identity, ("pid", "start_ticks"), "syscall subject")
        if (not positive_int(identity["pid"]) or type(identity["start_ticks"]) is not str
                or not re.fullmatch(r"[1-9][0-9]*", identity["start_ticks"])):
            raise ValueError("invalid comparison syscall subject")


def validate_job_denial_pair(ordinary, comparison, *, parent_binding, child_binding, approved_artifacts,
                             trusted_child_observations=None, trusted_parent_observations=None):
    """Positive row admission using independently authenticated ordinary and comparison observations."""
    validate_job_denial_pair_facts(ordinary, comparison, parent_binding=parent_binding,
                                   child_binding=child_binding, approved_artifacts=approved_artifacts)
    validate_job_denial_comparison(comparison, parent_binding=parent_binding, child_binding=child_binding,
                                   approved_artifacts=approved_artifacts,
                                   trusted_child_observations=trusted_child_observations)
    parent = observer_view(trusted_parent_observations, parent_binding, ordinary=True)
    fields(parent, ("ordinary",), "independent ordinary trial")
    subject = parent["ordinary"]
    validate_subject(subject, trusted_parent_observations["account"], trusted_parent_observations["host_namespaces"],
                     ordinary=True)
    kernel = ordinary["job_kernel_observation"]
    if (subject["pid"] != kernel["pid"] or subject["start_ticks"] != kernel["start"]
            or subject["cgroup"] != kernel["cgroup"] or subject["namespaces"] != kernel["namespaces"]
            or subject["invocation"] != ordinary["launcher_invocation"]
            or subject["launcher_digest"] != approved_artifacts["writ-job-launcher"]
            or trusted_parent_observations["host_namespaces"] != ordinary["observer_namespaces"]):
        raise ValueError("independent ordinary job identity differs")

    trial = fields(trusted_child_observations["trials"].get("comparison"),
                   ("subject", "targets", "denials", "host_locations"), "independent comparison")
    subject = trial["subject"]
    view = comparison["comparison"]
    validate_subject(subject, trusted_child_observations["account"], trusted_child_observations["host_namespaces"],
                     ordinary=False)
    if (subject["invocation"] != view["invocation"]
            or subject["launcher_digest"] != approved_artifacts["faults/writ-job-launcher"]
            or encode(trial["host_locations"]) != encode(view["host_locations"])
            or encode(trial["denials"]) != encode(view["denials"])):
        raise ValueError("independent comparison outcomes differ")
    fields(trial["targets"], COMPARISON_TARGETS, "independent comparison targets")
    for name, target in trial["targets"].items():
        fields(target, ("operation", "identity"), "independent comparison target")
        if target["operation"] != name or hashlib.sha256(encode(target)).hexdigest() != view["targets"][name]:
            raise ValueError("independent comparison target does not match measured operation")
        identity = target["identity"]
        validate_target_identity(name, identity)
        if name.startswith("sys_") or name == "unshare_user":
            if (identity["pid"], identity["start_ticks"]) != (subject["pid"], subject["start_ticks"]):
                raise ValueError("comparison syscall measured against a different subject")
    for path in PROTECTED:
        if trial["targets"]["read:" + path]["identity"] != trial["targets"]["write:" + path]["identity"]:
            raise ValueError("protected read and write have different targets")
    process_ids = set()
    for role in PROCESS_ROLES:
        target = trial["targets"][f"process_{role}_signal"]["identity"]
        if target != trial["targets"][f"process_{role}_trace"]["identity"] or target["pid"] in process_ids:
            raise ValueError("unbound comparison process role")
        process_ids.add(target["pid"])
