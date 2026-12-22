"""Run live reference probes and report only observed rows."""
from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import tempfile
import time

from broker_crash import observe_broker_crash
from deployment_report import prepare_governed_runner
from fault_observations import validate_ordinary_comparison, validate_session_evidence
from trial_measurement import read_trial, verified_measurement
from admission_trace import admission_trace
from desktop_fixture import desktop_fixture
from desktop_observe import desktop_control_rows, desktop_positive_checks, observe_desktop, platform_lifecycle
from fault_seed import FAULT_ONLY_CASES, load_fault_seed
from gate_evidence import check_binding, encode, parse, validate_observations
from job_denial import observe_ordinary_denials
from job_identity import job_identity_test
from launcher_admission import (
    EMPTY, job_root_events, ordinary_admission_checks, request_refusals, stable_inventory, watch_jobs_root,
)
from launcher_checks import (
    cancellation_diagnostic, pin_test, prerequisite_test, root_peer_refusal, supervisor_crash_test,
)
from launcher_measure import (
    cgroup_test, descriptor_test, filesystem_test, job_serial_control_verified,
    job_serial_controls, job_serial_diagnostic, job_serial_positive_verified, namespace_control_test,
    namespace_test, network_test, process_group_control,
    resource_enforcement, service_pid, service_pid_test, termination_test,
)
from peer_control import observe_peer_overflow
from reference_observe import REFERENCE_PROBES, probe_rows, reference_checks, runtime_control

INSTALL = Path("/opt/writ-ci/guest")
MEDIA = Path("/run/writ-ci-seed")
RESULT = Path("/var/lib/writ-ci/result.json")
BROKER_RESULT = RESULT.with_name("broker-crash.json")
OBSERVATIONS = RESULT.with_name("observations.json")
JOB_ROWS = {"P-USERNS", "P-FS", "P-NET", "P-PID", "P-CGROUP", "P-KILL", "P-LIMITS", "P-FD"}
SPECIALIZED_PROBES = JOB_ROWS | REFERENCE_PROBES | {
    "P-AGENT-DESKTOP", "P-JOB-IDENTITY", "P-JOB-DENY", "P-JOB-SERIAL", "P-LAUNCHER-ADMIT",
}
OPENAT2_ROWS = {"P-OPENAT2-POSITIVE", "P-OPENAT2-CONTROL"}


def verify_seed(binding):
    checksum = hashlib.sha256()
    with (MEDIA / "source.tar").open("rb") as archive:
        revision = subprocess.run(["/usr/bin/git", "get-tar-commit-id"], stdin=archive,
                                  capture_output=True, check=True, timeout=10).stdout
        if revision.strip().decode("ascii") != binding["source_sha"]:
            raise ValueError("seed commit differs from approval")
        archive.seek(0)
        while chunk := archive.read(1024 * 1024):
            checksum.update(chunk)
    if checksum.hexdigest() != binding["source_archive_sha256"]:
        raise ValueError("seed archive differs from approval")
    if (INSTALL / "source-revision").read_text().strip() != binding["source_sha"]:
        raise ValueError("guest probe binaries were built from a different source revision")


def observe(report, required, *, job, uid, started):
    rows = probe_rows((report, uid, started), uid)
    results = {}
    for name, probe in rows.items():
        # Direct job-UID probes are diagnostic. The contract requires launcher-mediated rows.
        if job or name in SPECIALIZED_PROBES or probe["status"] != "ok" or not probe["observations"]:
            continue
        positive, control = name + "-POSITIVE", name + "-CONTROL"
        if positive in required:
            results[positive] = {"outcome": "pass", "exit_code": 0}
        if control in required and runtime_control(probe):
            results[control] = {"outcome": "pass", "exit_code": 0}
    return results


@contextmanager
def openat2_bind_root():
    fixture = Path(tempfile.mkdtemp(prefix="m5a12-openat2-", dir="/var/tmp"))
    source = fixture / "source"
    target = fixture / "root" / "mnt"
    mounted = False
    try:
        target.mkdir(parents=True)
        source.mkdir()
        for directory in (fixture, source, target.parent, target):
            directory.chmod(0o755)
        canary = source / "f"
        canary.write_bytes(b"writ-openat2-bind-control\n")
        canary.chmod(0o644)
        try:
            subprocess.run(
                ["/usr/bin/mount", "--bind", source, target], check=True, timeout=10,
            )
            mounted = True
        except subprocess.CalledProcessError:
            yield None
            return
        if not (target / "f").samefile(canary):
            raise ValueError("openat2 control did not mount the expected fixture")
        yield fixture
    finally:
        if mounted:
            subprocess.run(["/usr/bin/umount", target], check=True, timeout=10)
        shutil.rmtree(fixture)


def run_probe(user, scratch, *, xdev_root=None, extra=()):
    started = int(time.time())
    fixture_args = ["--xdev-root", xdev_root] if xdev_root is not None else []
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            ["/usr/bin/systemd-run", "--quiet", "--wait", "--pipe", "--collect",
             "--property=Delegate=yes", "--property=RuntimeMaxSec=240", f"--property=User={user}",
             "/usr/local/libexec/writ/writ-probe", "report", "--cgroup-delegated", "--scratch", scratch,
             *fixture_args, *extra],
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, timeout=250,
        )
        if result.returncode not in (0, 1):
            raise ValueError(f"live probe process failed: {user}")
        output.seek(0)
        raw = output.read(65537)
    return parse(raw), pwd.getpwnam(user).pw_uid, started


def observe_pair(name, check, binding, required, results):
    positive, control = name + "-POSITIVE", name + "-CONTROL"
    if not required.intersection({positive, control}):
        return
    try:
        enforced, measured_control = check(binding)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"{name} qualification unavailable: {error}", flush=True)
        return
    for row, measured in ((positive, enforced), (control, enforced and measured_control)):
        if row in required and measured:
            results[row] = {"outcome": "pass", "exit_code": 0}


def main():
    marker = Path("/etc/writ-disposable-vm")
    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or marker.read_bytes() != b"writ-disposable-vm/1\nname=writ-m5a12-qualification\n"):
        raise ValueError("dedicated qualification guest marker is missing")
    subprocess.run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True, timeout=10)
    if sorted(p.name for p in Path("/sys/class/net").iterdir()) != ["lo"]:
        raise ValueError("qualification guest has a network interface")
    with (MEDIA / "binding.json").open("rb") as stream:
        binding = parse(stream.read(65537))
    check_binding(binding)
    verify_seed(binding)
    manifest = (INSTALL / "required-results.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != binding["manifest_sha256"]:
        raise ValueError("guest manifest differs from approval")
    matrix_required = set(parse(manifest))
    if not FAULT_ONLY_CASES <= matrix_required:
        raise ValueError("fault cases differ from the pinned matrix")
    required = matrix_required - FAULT_ONLY_CASES
    fault_report, fault_sha256 = load_fault_seed(MEDIA, binding)
    results = dict(fault_report["results"]) if fault_report is not None else {}
    observations = {"binding": binding, "reference": {}, "desktop": {}, "deployment": {}}
    fault_cases = sorted(results)
    subprocess.run(
        ["/usr/bin/systemctl", "start", "writ-jobs.slice", "writ-job-launcher.socket"],
        check=True, timeout=20,
    )
    if (required.intersection({"BROKER-CRASH", "P-PID-POSITIVE", "P-NET-POSITIVE"})
            or any(row.rsplit("-", 1)[0] in REFERENCE_PROBES for row in required)):
        service = subprocess.run(["/usr/bin/systemctl", "start", "writ.service"], timeout=20)
        if service.returncode:
            print("Production service unavailable for live PID and broker observations", flush=True)
    if required.intersection(OPENAT2_ROWS):
        with openat2_bind_root() as fixture:
            report, uid, started = run_probe("writ", "/var/lib/writ/run", xdev_root=fixture)
            service_rows = required if fixture is not None else required - OPENAT2_ROWS
    else:
        report, uid, started = run_probe("writ", "/var/lib/writ/run")
        service_rows = required
    results.update(observe(report, service_rows, job=False, uid=uid, started=started))
    if any(row.rsplit("-", 1)[0] in REFERENCE_PROBES for row in required):
        try:
            rows, observations["reference"] = reference_checks(
                lambda extra: run_probe("writ", "/var/lib/writ/run", extra=extra), service_pid()
            )
            results.update({name: outcome for name, outcome in rows.items() if name in required})
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"Reference service observations unavailable: {error}", flush=True)
    if "P-PEERCRED-CONTROL" in required and "P-PEERCRED-POSITIVE" in results:
        try:
            overflow = observe_peer_overflow(binding)
            if overflow:
                observations["reference"]["peer_overflow"] = overflow
                results["P-PEERCRED-CONTROL"] = {"outcome": "pass", "exit_code": 0}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"Peer overflow observation unavailable: {error}", flush=True)
    if any(row.startswith("P-AGENT-DESKTOP-") for row in required):
        try:
            with desktop_fixture(binding) as fixture:
                desktop = observe_desktop(fixture)
                desktop["fixture"] = fixture
            if "P-AGENT-DESKTOP-CONTROL" in required and desktop_control_rows(desktop):
                results["P-AGENT-DESKTOP-CONTROL"] = {"outcome": "pass", "exit_code": 0}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            desktop = {"scope": "desktop observation unavailable", "reason": str(error)}
        if "P-AGENT-DESKTOP-POSITIVE" in required:
            case = "P-AGENT-DESKTOP-POSITIVE"
            try:
                desktop["positive_checks"] = desktop_positive_checks(desktop, binding=binding)
                if all(desktop["positive_checks"].values()) and fault_report is not None:
                    desktop["lifetime_measurement"] = read_trial(case, request={
                        "binding": binding, "human_session": fixture["human_session"],
                        "before_login_ns": fixture["before_login_ns"], "after_cleanup_ns": fixture["after_cleanup_ns"],
                    })
                    signed = verified_measurement(desktop["lifetime_measurement"], case, binding,
                                                  fault_report["child_binding"], fault_report["artifacts"])
                    platform = signed["platform"]
                    desktop["platform_lifecycle"] = platform_lifecycle(platform["boot_id"], platform["human_session"])
                    validate_session_evidence(case, desktop, binding, fault_report)
                    results[case] = {"outcome": "pass", "exit_code": 0}
            except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
                print(f"Desktop positive evidence unavailable: {error}", flush=True)
        observations["desktop"] = desktop
        print("Desktop components: " + json.dumps(desktop.get("positive_checks", {}), sort_keys=True), flush=True)
    launcher_checks = {
        "P-USERNS-POSITIVE": namespace_test,
        "P-PID-POSITIVE": service_pid_test,
        "P-NET-POSITIVE": network_test,
        "P-KILL-POSITIVE": termination_test,
        "P-KILL-CONTROL": process_group_control,
        "LAUNCHER-PREREQUISITE-REFUSAL": prerequisite_test,
        "RUNTIME-PIN-REFUSAL": pin_test,
    }
    for row, check in launcher_checks.items():
        if row in required and check(binding):
            results[row] = {"outcome": "pass", "exit_code": 0}
    if "P-LAUNCHER-ADMIT-POSITIVE" in required:
        try:
            with ExitStack() as window:
                trace = None
                try:
                    trace = window.enter_context(admission_trace(binding["run_id"]))
                except (OSError, ValueError) as error:
                    print(f"Launcher lifecycle trace unavailable: {error}", flush=True)
                whole_watch = window.enter_context(watch_jobs_root())
                started_ns = time.monotonic_ns()
                uid = pwd.getpwnam("writ-job").pw_uid
                with watch_jobs_root() as watch:
                    before = stable_inventory(uid)
                    root_peer = root_peer_refusal() if before == EMPTY else {}
                    after = stable_inventory(uid)
                    events = job_root_events(*watch)
                if root_peer and after == EMPTY and not events:
                    observations["reference"]["launcher_root_peer"] = root_peer | {
                        "binding": binding, "before": before, "after": after, "jobs_root_events": events,
                    }
                admission = request_refusals(binding)
                observations["reference"]["launcher_admission"] = admission
                admission["component_checks"] = ordinary_admission_checks(
                    binding, observations["reference"].get("launcher_root_peer", {}), admission,
                )
                finished_ns = time.monotonic_ns()
                storage_events = job_root_events(*whole_watch)
            if trace is not None and fault_report is not None:
                case = "P-LAUNCHER-ADMIT-POSITIVE"
                admission["window"] = {
                    "start_ns": started_ns, "end_ns": finished_ns,
                    "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                    "trace": trace, "jobs_root_events": storage_events,
                }
                admission["overflow_measurement"] = read_trial(case, request={"binding": binding, "window": admission["window"]})
                validate_session_evidence(case, observations["reference"], binding, fault_report)
                results[case] = {"outcome": "pass", "exit_code": 0}
        except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
            print(f"Launcher admission observation unavailable: {error}", flush=True)
    if "P-FD-POSITIVE" in required:
        try:
            descriptors = descriptor_test(binding)
            observations["reference"]["job_descriptors"] = descriptors
            paired = {"primary": descriptors, "measurement": read_trial("P-FD-POSITIVE", request={
                "binding": binding, "launcher_invocation": descriptors["launcher_invocation"],
            })}
            observations["reference"]["job_descriptors"] = paired
            validate_ordinary_comparison("P-FD-POSITIVE", paired, binding, fault_report)
            results["P-FD-POSITIVE"] = {"outcome": "pass", "exit_code": 0}
        except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"Launcher descriptor observation unavailable: {error}", flush=True)
    serial_checks = {
        "P-JOB-SERIAL-POSITIVE": ("job_serial", job_serial_diagnostic, job_serial_positive_verified),
        "P-JOB-SERIAL-CONTROL": ("job_serial_control", job_serial_controls, job_serial_control_verified),
    }
    for row, (label, collect_serial, verify_serial) in serial_checks.items():
        if row not in required:
            continue
        try:
            serial = collect_serial(binding)
            observations["reference"][label] = serial
            if verify_serial(serial):
                results[row] = {"outcome": "pass", "exit_code": 0}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"{row} observation unavailable: {error}", flush=True)
    if "P-JOB-DENY-POSITIVE" in required:
        try:
            evidence = observe_ordinary_denials(binding)
            if evidence:
                observations["reference"]["job_denial_ordinary"] = evidence
                paired = {"primary": evidence, "measurement": read_trial("P-JOB-DENY-POSITIVE", request={
                    "binding": binding, "launcher_invocation": evidence["launcher_invocation"],
                })}
                observations["reference"]["job_denial_ordinary"] = paired
                validate_ordinary_comparison("P-JOB-DENY-POSITIVE", paired, binding, fault_report)
                results["P-JOB-DENY-POSITIVE"] = {"outcome": "pass", "exit_code": 0}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"Ordinary job denial observation unavailable: {error}", flush=True)
    if "P-JOB-IDENTITY-POSITIVE" in required:
        try:
            identity = job_identity_test(binding)
            if identity:
                observations["reference"]["job_identity"] = identity
                results["P-JOB-IDENTITY-POSITIVE"] = {"outcome": "pass", "exit_code": 0}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"Job identity observation unavailable: {error}", flush=True)
    if "P-KILL-POSITIVE" in required:
        print(f"Launcher cancellation diagnostic: {cancellation_diagnostic(binding)}", flush=True)
    for name, check in (("P-FS", filesystem_test), ("P-CGROUP", cgroup_test),
                        ("P-LIMITS", resource_enforcement)):
        observe_pair(name, check, binding, required, results)
    if "SUPERVISOR-CRASH" in required and supervisor_crash_test(binding):
        results["SUPERVISOR-CRASH"] = {"outcome": "pass", "exit_code": 0}
    if "P-USERNS-POSITIVE" in results and "P-USERNS-CONTROL" in required:
        try:
            if namespace_control_test():
                results["P-USERNS-CONTROL"] = {"outcome": "pass", "exit_code": 0}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"P-USERNS control unavailable: {error}", flush=True)
    if "BROKER-CRASH" in required:
        try:
            proof = prepare_governed_runner(binding, manifest, results)
            observations["deployment"] = parse(proof)
            broker = observe_broker_crash(binding)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            broker = None
            print(f"Governed runner unavailable for broker crash: {error}", flush=True)
        if broker is not None:
            print("Production broker crash: " + json.dumps(broker, sort_keys=True), flush=True)
            with BROKER_RESULT.open("xb") as output:
                output.write(encode({"binding": binding, "observation": broker}))
            results["BROKER-CRASH"] = {"outcome": "pass", "exit_code": 0}
    if fault_sha256 is not None:
        observations["reference"]["fault_guest"] = {"report_sha256": fault_sha256, "cases": fault_cases}
    observed_bytes = encode(observations)
    validate_observations(observed_bytes, binding)
    with OBSERVATIONS.open("xb") as output:
        output.write(observed_bytes)
    with RESULT.open("xb") as output:
        output.write(encode({"binding": binding, "results": results}))
    missing = sorted(matrix_required - results.keys())
    if missing:
        print("Unobserved matrix rows: " + ", ".join(missing), flush=True)


if __name__ == "__main__":
    main()
