"""Run only the owner-plan cases in the separately sealed, networkless child."""
from contextlib import contextmanager
from functools import partial
import hashlib
import os
from pathlib import Path
import pwd
import stat
import subprocess

from fault_seed import ATTEMPT_FIELDS, MEASURED_CONTRACT, FAULT_ONLY_CASES, LIMIT, PASS, mount_id, verify_seed_mount
from gate_evidence import check_binding, encode, parse
from job_identity_control import job_identity_control
from launcher_admission import APPARMOR, EMPTY, UNIT_ROOTS, effective_dropins, stable_inventory, static_findings
from launcher_admission_control import observe_admission_control
from namespace_control import network_control, pid_control
from reference_observe import confirm_guest
from run_matrix import INSTALL, MEDIA, verify_seed
from trial_measurement import KEY_ARTIFACT, read_trial
from fault_observations import validate_comparison_controls

FAULT = Path("/opt/writ-ci/fault")
LAUNCHER = FAULT / "writ-job-launcher"
HELPER = FAULT / "writ-cgroup-exec"
RELEASE = Path("/usr/local/libexec/writ")
SOCKET = "writ-job-launcher.socket"
DROP_IN = Path("/run/systemd/system/writ-job-launcher@.service.d/90-writ-qualification.conf")
RESULT = Path("/var/lib/writ-ci/fault-report.json")
PLAN_CONTRACT = "writ-m5a12-fault-plan/1"
MODES = {
    "skip-setgroups", "qualification-gate-eof", "admit-baseline", "admit-agent", "network-visible", "pid-visible",
}
ARTIFACTS = {
    "writ-job-launcher": RELEASE / LAUNCHER.name,
    "writ-cgroup-exec": RELEASE / HELPER.name,
    "faults/writ-job-launcher": LAUNCHER,
    "faults/writ-cgroup-exec": HELPER,
}


def systemctl(*args):
    subprocess.run(["/usr/bin/systemctl", *args], check=True, timeout=25)


def read_seed(directory, name, identity):
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    descriptor = os.open(name, flags, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or info.st_nlink != 1 or not 0 < info.st_size <= LIMIT
                or mount_id(descriptor) != identity):
            raise ValueError("invalid fault seed record: " + name)
        raw = stream.read(LIMIT + 1)
        if len(raw) != info.st_size:
            raise ValueError("fault seed record size changed: " + name)
        return raw


def validate_plan(raw, child):
    check_binding(child)
    plan = parse(raw)
    if (type(plan) is not dict
            or set(plan) != {"contract", "parent_binding", "child_binding", "artifacts", "cases"}
            or plan["contract"] != PLAN_CONTRACT or encode(plan) != raw
            or encode(plan["child_binding"]) != encode(child)):
        raise ValueError("fault plan differs from the exact admitted child")
    parent = plan["parent_binding"]
    check_binding(parent)
    if (parent["run_id"] == child["run_id"] or parent["image_sha256"] == child["image_sha256"]
            or any(parent[key] != value for key, value in child.items() if key not in ATTEMPT_FIELDS)):
        raise ValueError("fault plan must name separate attempts and images on the same source")
    cases = plan["cases"]
    if (type(cases) is not list or not cases or any(type(case) is not str for case in cases)
            or cases != sorted(set(cases)) or not set(cases) <= FAULT_ONLY_CASES):
        raise ValueError("unexpected fault plan cases")
    return plan


def artifact_digests():
    result = {}
    for name, path in ARTIFACTS.items():
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK),
                       "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o7022
                    or info.st_nlink != 1 or not info.st_mode & stat.S_IXUSR):
                raise ValueError("unprotected fault trial executable: " + name)
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if len(set(result.values())) != len(result):
        raise ValueError("fault and release artifact roles must have distinct digests")
    return result


@contextmanager
def activate_fault(mode, approved, *, config=None):
    if mode not in MODES:
        raise ValueError("unreviewed qualification fault mode")
    if artifact_digests() != approved:
        raise ValueError("fault trial artifacts differ from the approved plan")
    if (config is not None) != (mode == "admit-agent"):
        raise ValueError("unexpected fault configuration override")
    uid = pwd.getpwnam("writ-job").pw_uid
    systemctl("stop", SOCKET)
    if stable_inventory(uid) != EMPTY:
        raise ValueError("launcher state remains after stopping the fault socket")
    try:
        with open_drop_in(mode, config):
            systemctl("daemon-reload")
            systemctl("start", SOCKET)
            try:
                yield {"hello_launcher_digest": "sha256:" + approved["faults/writ-job-launcher"],
                       "hello_exec_digest": "sha256:" + approved["faults/writ-cgroup-exec"]}
            finally:
                systemctl("stop", SOCKET)
                if stable_inventory(uid) != EMPTY:
                    raise ValueError("launcher state remains after the fault case")
    finally:
        if not DROP_IN.parent.exists() and stable_inventory(uid) == EMPTY:
            systemctl("daemon-reload")
            systemctl("start", SOCKET)
    if artifact_digests() != approved:
        raise ValueError("fault trial artifacts changed")


@contextmanager
def open_drop_in(mode, config):
    DROP_IN.parent.mkdir(mode=0o755, exist_ok=False)
    try:
        with DROP_IN.open("x") as stream:
            stream.write("[Service]\n"
                         f"ExecStart=\nExecStart={LAUNCHER}\n"
                         f"BindReadOnlyPaths={HELPER}:{RELEASE / HELPER.name}\n"
                         f"Environment=WRIT_TEST_FAULT={mode}\n")
            if mode == "network-visible":
                stream.write("PrivateNetwork=no\n")
            if config is not None:
                stream.write(f"BindReadOnlyPaths={config}:/etc/writ-launcher/launcher.json\n")
        yield
    finally:
        DROP_IN.unlink(missing_ok=True)
        DROP_IN.parent.rmdir()


def dispatch(plan, producers):
    missing = set(plan["cases"]) - producers.keys()
    if missing:
        raise ValueError("fault case producer unavailable: " + ", ".join(sorted(missing)))
    observations = {}
    for name in plan["cases"]:
        observation = producers[name](plan["child_binding"])
        if type(observation) is not dict or not observation:
            raise ValueError("fault case lacks qualifying observations: " + name)
        observations[name] = observation
    return observations


def write_record(path, value):
    raw = encode(value)
    if len(raw) > LIMIT:
        raise ValueError("fault observation record exceeds stopped-disk evidence budget")
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def main():
    confirm_guest()
    if Path("/etc/systemd/system/writ-ci-containment.service").exists():
        raise ValueError("ordinary qualification unit present in fault image")
    if os.path.lexists(RESULT):
        raise ValueError("fault evidence already exists")
    directory = os.open(MEDIA, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        identity = verify_seed_mount(MEDIA, directory)
        child = parse(read_seed(directory, "binding.json", identity))
        plan = validate_plan(read_seed(directory, "fault-plan.json", identity), child)
    finally:
        os.close(directory)
    verify_seed(child)
    if hashlib.sha256((INSTALL / "required-results.json").read_bytes()).hexdigest() != child["manifest_sha256"]:
        raise ValueError("fault image matrix differs from the approved manifest")
    approved = artifact_digests()
    planned = dict(plan["artifacts"])
    # The optional public data artifact authenticates the independent measurements.
    # Its bytes arrive in each envelope. All four installed executable pins remain mandatory.
    planned.pop(KEY_ARTIFACT, None)
    if approved != planned:
        raise ValueError("fault image executables differ from the owner plan")
    if static_findings(UNIT_ROOTS, APPARMOR) or any(effective_dropins().values()):
        raise ValueError("unexpected launcher override in fault image")
    activate = partial(activate_fault, approved=approved)
    producers = {
        "P-NET-CONTROL": partial(network_control, activate_fault=activate),
        "P-PID-CONTROL": partial(pid_control, activate_fault=activate),
        "P-JOB-IDENTITY-CONTROL": partial(job_identity_control, activate_fault=activate),
        "P-LAUNCHER-ADMIT-CONTROL": partial(observe_admission_control, activate=activate,
                                            fault_artifact_dir=FAULT),
    }
    # The independent fault team supplies these completed trial records. No local
    # control is inferred from an inbox file until its evidence has been verified.
    for case in ("P-FD-CONTROL", "P-JOB-DENY-CONTROL"):
        producers[case] = lambda _binding, name=case: read_trial(name)
    systemctl("start", "writ-jobs.slice", SOCKET)
    try:
        measured = dispatch(plan, producers)
    finally:
        systemctl("stop", SOCKET)
    if stable_inventory(pwd.getpwnam("writ-job").pw_uid) != EMPTY:
        raise ValueError("fault trial left launcher resources")
    validate_comparison_controls(measured, plan["parent_binding"], child, plan["artifacts"])
    write_record(RESULT, {
        "contract": MEASURED_CONTRACT, "parent_binding": plan["parent_binding"], "child_binding": child,
        "artifacts": plan["artifacts"], "results": {case: PASS for case in measured},
        "observations": measured,
    })


if __name__ == "__main__":
    main()
