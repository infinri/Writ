"""Conventional, synthetic records only. No guest or protected service is used."""
from copy import deepcopy
import errno
import hashlib
import unittest

from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode
import job_denial_evidence as denial


def inventory(paths):
    return {name: [1, index + 1, 0, 0, 0o700] for index, name in enumerate(sorted(paths))}


def comparison_fixture(parent, child, artifacts):
    targets = {name: hashlib.sha256(name.encode()).hexdigest() for name in denial.COMPARISON_TARGETS}
    view = {"invocation": "a" * 32, "targets": targets,
            "denials": {name: {"target_sha256": digest, "errno": errno.EPERM} for name, digest in targets.items()},
            "host_locations": dict.fromkeys(denial.ALL_LOCATIONS, "absent")}
    controls = {}
    for index, name in enumerate(denial.CONTROL_NAMES):
        marker = hashlib.sha256((child["run_id"] + "\n" + name + "\n").encode()).hexdigest()
        protected = "denied" if name in ("child_label", "loose_canary") else "absent"
        controls[name] = {"invocation": f"{index + 1:032x}", "target_before": f"{index + 1:064x}",
                          "target_after": f"{index + 1:064x}", "protected": protected,
                          "changed": "allowed" if name == "child_label" else marker, "restored": protected}
    return {"contract": "writ-job-denial-comparison/1", "parent_binding": parent, "child_binding": child,
            "artifacts": artifacts.copy(), "comparison": view, "controls": controls}


def ordinary_fixture(parent, artifacts):
    group = "/writ.slice/writ-jobs.slice/writ-job-launcher@test.service/job"
    files = ["/sys/fs/cgroup" + group + "/" + name for name in denial.JOB_CGROUP_FILES.values()]
    files += ["/sys/fs/cgroup/writ.slice/writ-jobs.slice/" + name for name in denial.SLICE_CGROUP_FILES.values()]
    links = {name: f"{name}:[2]" for name in denial.NAMESPACE_TYPES}
    pins = {field: "sha256:" + artifacts[name] for field, name in denial.RELEASE_PINS.items()}
    opens = {f"{kind}{i}": "closed" for i in range(len(denial.PROTECTED)) for kind in ("read", "write")}
    opens.update({f"location{i}": "written" for i in range(len(denial.HOST_LOCATIONS))})
    return {
        "parent_binding": parent, "launcher_invocation": "f" * 32,
        "launcher_result": {"instance": "test", "started": "1", "outcome": "finished", "result_exit_status": "0",
                            "result_populated_zero": "true", "result_reason": "exited", "result_cgroup_kill_used": "true",
                            "peer_uid": "0", "hello_build": "release", **pins},
        "observer_namespaces": {name: f"{name}:[1]" for name in links},
        "job_namespace_links": {**links, "cgroup_membership": "0::/"},
        "job_kernel_observation": {"pid": 123, "start": "12", "cgroup": group, "control_files": inventory(files),
                                   "namespaces": links},
        "process_targets": {role: {"pid": i + 5, "start_ticks": "1"} for i, role in enumerate(denial.PROCESS_ROLES)},
        "process_rights": dict.fromkeys(denial.PROCESS_RIGHTS, "EPERM"), "process_rights_verified": True,
        "socket_denial": dict.fromkeys(denial.ENDPOINTS, f"errno:{errno.EACCES}"), "socket_denial_verified": True,
        "cgroup_write_open": dict.fromkeys(denial.JOB_CGROUP_FILES.keys() | denial.SLICE_CGROUP_FILES.keys(), "EPERM"),
        "cgroup_write_open_verified": True,
        "syscalls": dict.fromkeys(("io_uring_setup", "bpf", "perf_event_open", "userfaultfd",
                                   "add_key", "join_session_keyring"), "EPERM"),
        "open_and_write": opens, "host_targets": inventory(set(denial.PROTECTED) | set(denial.HOST_LOCATIONS)),
        "host_endpoint_identities": inventory(denial.SOCKET_TARGETS.values()), "host_canaries_observed": [],
        "host_canaries_removed": True, "mqueue": {"job_observation": "queued", "host_mounted_before": True,
                                                 "host_mounted_after": True, "host_queue_seen": False},
    }


def observer_fixtures(parent_binding, child_binding, artifacts, ordinary, control):
    """Supply synthetic observations separately from their paired guest records."""
    account = {"name": "writ-job", "uid": 321, "gid": 322}
    baseline = {key: f"{key}:[1]" for key in ("pid", "user", "mnt", "net", "ipc")}
    child = {"binding": child_binding, "host_namespaces": baseline, "account": account, "trials": {}}
    base_subject = {
        "pid": 123, "start_ticks": "12", "uids": ["321"] * 4, "gids": ["322"] * 4, "groups": [],
        "apparmor": "writ-job-child (enforce)", "launcher_digest": artifacts["faults/writ-job-launcher"],
        "cgroup": "/writ.slice/writ-jobs.slice/test-only.service",
        "namespaces": {key: f"{key}:[{1 if key in ('pid', 'user') else 2}]" for key in baseline},
    }
    for name, ctrl in control["controls"].items():
        target = inventory([name])
        ctrl["target_before"] = ctrl["target_after"] = hashlib.sha256(encode(target)).hexdigest()
        phases = {phase: ctrl[phase] for phase in ("protected", "changed", "restored")}
        subject = base_subject | {"invocation": ctrl["invocation"]}
        if name == "child_label":
            subject["apparmor"] = "unconfined"
            phases["changed"] = {"user_namespace": "user:[7]", "usable": True}
        child["trials"][name] = {"subject": subject, "target": target, "target_after": target,
                                 "observed": phases}
    view = control["comparison"]
    targets = {}
    for index, name in enumerate(denial.COMPARISON_TARGETS):
        if ":" in name:
            identity = inventory([name.split(":", 1)[1]])
        elif name in denial.PROCESS_RIGHTS:
            role = name.split("_")[1]
            identity = {"pid": denial.PROCESS_ROLES.index(role) + 5, "start_ticks": "1"}
        elif name in denial.JOB_CGROUP_FILES or name in denial.SLICE_CGROUP_FILES:
            identity = inventory([(denial.JOB_CGROUP_FILES | denial.SLICE_CGROUP_FILES)[name]])
        elif name in ("host_socket", "admin_socket", "launch_socket"):
            unit = {"host_socket": "writ-host.socket", "admin_socket": "writ-admin.socket",
                    "launch_socket": "writ-job-launcher.socket"}[name]
            identity = inventory([denial.SOCKET_TARGETS[unit]])
        elif name in ("approval_socket", "abstract_socket"):
            address = "127.0.0.1:38173" if name == "approval_socket" else "writ-m5a12-" + child_binding["run_id"][:16]
            identity = {"address": address, "listener_inode": index + 1}
        elif name == "exec_private_bwrap_userns":
            identity = inventory(["/usr/local/libexec/writ/bwrap"])
        else:
            identity = {"pid": base_subject["pid"], "start_ticks": base_subject["start_ticks"]}
        targets[name] = {"operation": name, "identity": identity}
        digest = hashlib.sha256(encode(targets[name])).hexdigest()
        view["targets"][name] = digest
        view["denials"][name]["target_sha256"] = digest
    child["trials"]["comparison"] = {"subject": base_subject | {"invocation": view["invocation"]},
                                     "targets": targets, "denials": deepcopy(view["denials"]),
                                     "host_locations": deepcopy(view["host_locations"])}
    kernel = ordinary["job_kernel_observation"]
    subject = base_subject | {"invocation": ordinary["launcher_invocation"], "namespaces": kernel["namespaces"],
                              "cgroup": kernel["cgroup"], "launcher_digest": artifacts["writ-job-launcher"],
                              "apparmor": "writ-bwrap//&writ-job-child (enforce)"}
    parent = {"binding": parent_binding, "account": account, "host_namespaces": ordinary["observer_namespaces"],
              "trials": {"ordinary": subject}}
    return parent, child


class JobDenialEvidenceTest(unittest.TestCase):
    def setUp(self):
        facts = {key: "a" * length for key, length in DIGESTS.items()}
        facts.update(repo=REPO, ref=REF, pr=321, manifest_sha256=MANIFEST)
        self.parent = dict(facts, run_id="1" * 64, issued=10, expires=310)
        self.child = dict(self.parent, image_sha256="b" * 64, run_id="2" * 64)
        self.artifacts = {"writ-job-launcher": "c" * 64, "writ-cgroup-exec": "d" * 64}
        self.context = dict(parent_binding=self.parent, child_binding=self.child, approved_artifacts=self.artifacts)
        self.control = comparison_fixture(self.parent, self.child, self.artifacts)
        self.ordinary = ordinary_fixture(self.parent, self.artifacts)

    def test_complete_partial_records_cannot_award_either_row(self):
        denial.validate_job_denial_pair_facts(self.ordinary, self.control, **self.context)
        with self.assertRaisesRegex(ValueError, "lacks independently verified"):
            denial.validate_job_denial_comparison(self.control, **self.context)
        with self.assertRaisesRegex(ValueError, "lacks independently verified"):
            denial.validate_job_denial_pair(self.ordinary, self.control, **self.context)
        controls_only = self.control | {"comparison": None}
        denial.validate_job_denial_control_facts(controls_only, **self.context)
        with self.assertRaisesRegex(ValueError, "comparison view"):
            denial.validate_job_denial_pair_facts(self.ordinary, controls_only, **self.context)

    def test_control_checks_every_location_and_independent_binding(self):
        for name in denial.CONTROL_NAMES:
            with self.subTest(name=name), self.assertRaises(ValueError):
                changed = deepcopy(self.control)
                changed["controls"][name]["restored"] = "unverified"
                denial.validate_job_denial_control_facts(changed, **self.context)
        for key, value in (("child_binding", self.parent), ("parent_binding", self.child),
                           ("approved_artifacts", {"writ-job-launcher": "e" * 64})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                denial.validate_job_denial_control_facts(self.control, **(self.context | {key: value}))
        changed = deepcopy(self.control)
        changed["controls"]["/tmp"]["changed"] = changed["controls"]["/run"]["changed"]
        with self.assertRaises(ValueError):
            denial.validate_job_denial_control_facts(changed, **self.context)

    def test_missing_or_irrelevant_denial_cannot_fill_comparison_view(self):
        for target in denial.COMPARISON_TARGETS:
            with self.subTest(target=target), self.assertRaises(ValueError):
                changed = deepcopy(self.control)
                changed["comparison"]["denials"][target]["errno"] = errno.EINVAL
                denial.validate_job_denial_pair_facts(self.ordinary, changed, **self.context)

    def test_ordinary_raw_evidence_required_with_positive_summary_flags(self):
        for section, key, value in (
                ("process_rights", "process_service_trace", "allowed"), ("socket_denial", "host_socket", []),
                ("cgroup_write_open", "slice_procs", "allowed"), ("observer_namespaces", "mnt", None),
                ("job_kernel_observation", "cgroup", "/another-job"), ("mqueue", "host_mounted_after", False),
                ("open_and_write", "read0", "open"), ("syscalls", "io_uring_setup", "errno:22"),
                ("launcher_result", "hello_launcher_digest", "sha256:" + "0" * 64)):
            with self.subTest(section=section), self.assertRaises(ValueError):
                changed = deepcopy(self.ordinary)
                changed[section][key] = value
                denial.validate_job_denial_pair_facts(changed, self.control, **self.context)

    def test_trusted_observer_record_cannot_be_replaced_with_a_child_claim(self):
        with self.assertRaisesRegex(ValueError, "independent observer"):
            denial.validate_job_denial_comparison(self.control, **self.context,
                                                 trusted_child_observations=self.control)

    def test_subject_checks_all_uid_fields_namespaces_profile_and_cgroup(self):
        account = {"name": "writ-job", "uid": 321, "gid": 322}
        baseline = {name: f"{name}:[1]" for name in ("pid", "user", "mnt", "net", "ipc")}
        subject = {
            "pid": 123, "start_ticks": "12", "invocation": "f" * 32,
            "cgroup": "/writ.slice/writ-jobs.slice/test-only.service", "uids": ["321"] * 4, "gids": ["322"] * 4,
            "groups": [], "apparmor": "writ-job-child (enforce)", "launcher_digest": "e" * 64,
            "namespaces": {k: f"{k}:[{1 if k in ('pid', 'user') else 2}]" for k in baseline},
        }
        denial.validate_subject(subject, account, baseline, ordinary=False)
        for key, value in (("uids", ["0"] + ["321"] * 3), ("gids", ["321"] * 4),
                           ("apparmor", "unconfined"), ("groups", ["0"]), ("namespaces", baseline),
                           ("cgroup", "/other.slice/test-only.service"), ("pid", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                denial.validate_subject(subject | {key: value}, account, baseline, ordinary=False)
        self.assertIsNone(denial.validate_subject(subject | {"apparmor": "unconfined"},
                                                  account, baseline, ordinary=False, changed_label=True))

    def test_usable_namespace_required_in_independent_control(self):
        phases = {"protected": "denied", "changed": {"user_namespace": "user:[7]", "usable": True},
                  "restored": "denied"}
        denial.controlled_observation(phases, "child_label", "allowed")
        for invalid in ("allowed", {"user_namespace": "user:[7]", "usable": False}):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                denial.controlled_observation(phases | {"changed": invalid}, "child_label", "allowed")

    def test_independent_measurements_join_to_same_attempt_instance_and_targets(self):
        self.artifacts["faults/writ-job-launcher"] = "e" * 64
        self.control["artifacts"] = self.artifacts.copy()
        parent, child = observer_fixtures(self.parent, self.child, self.artifacts, self.ordinary, self.control)
        subject = parent["trials"]["ordinary"]
        def evaluate():
            denial.validate_job_denial_pair(self.ordinary, self.control, **self.context,
                                            trusted_child_observations=child, trusted_parent_observations=parent)
        evaluate()
        subject["start_ticks"] = "13"
        with self.assertRaisesRegex(ValueError, "ordinary job identity"):
            evaluate()
        subject["start_ticks"] = "12"
        child["trials"]["/tmp"]["observed"]["restored"] = "present"
        with self.assertRaisesRegex(ValueError, "restoration"):
            evaluate()
