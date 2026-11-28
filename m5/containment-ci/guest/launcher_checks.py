"""Fail-closed launcher observations made in the disposable qualification guest."""
from contextlib import contextmanager
import grp
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import tempfile
import time

CONFIG = Path("/etc/writ-launcher/launcher.json")
RUN_ROOT = Path("/var/lib/writ/run")
JOBS = Path("/var/lib/writ-jobs")
SLICE = Path("/sys/fs/cgroup/writ.slice/writ-jobs.slice")
SOCKET = "/run/writ-launcher/launch.sock"
CLIENT = "/opt/writ-ci/guest/launch-client.py"
UNIT = re.compile(r"writ-job-launcher@([a-zA-Z0-9_.:@-]+)\.service")



def root_peer_refusal():
    """Observe the ordinary launcher's decision on a live root connection."""
    launcher = "/usr/local/libexec/writ/writ-job-launcher"
    journal = ["/usr/bin/journalctl", "--quiet", "--no-pager", "--boot", "--output=json"]
    previous = subprocess.run([*journal, "-n", "1"], check=True, capture_output=True,
                              text=True, timeout=5).stdout
    cursor = json.loads(previous)["__CURSOR"]
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        connection.connect(SOCKET)
        if connection.recv(1) != b"":
            return {}
    # Synchronize the guest journal after observing EOF before looking for the
    # launcher record. Credential refusal is logged before any request read.
    subprocess.run(["/usr/bin/journalctl", "--sync"], check=True, timeout=5)
    records = subprocess.run(
        [*journal, "--after-cursor", cursor, f"_EXE={launcher}", "_UID=0"],
        check=True, capture_output=True, text=True, timeout=5,
    ).stdout
    return root_peer_evidence(records)


def root_peer_evidence(records):
    entries = [json.loads(line) for line in records.splitlines()]
    refusals = [entry for entry in entries if entry.get("MESSAGE") == "writ-job-launcher: peer uid 0 refused"]
    if len(refusals) != 1:
        return {}
    refusal = refusals[0]
    unit = refusal.get("_SYSTEMD_UNIT", "")
    invocation = refusal.get("_SYSTEMD_INVOCATION_ID", "")
    cgroup = "/" + str(SLICE.relative_to("/sys/fs/cgroup")) + "/" + unit
    if (not UNIT.fullmatch(unit) or not re.fullmatch(r"[0-9a-f]{32}", invocation)
            or not re.fullmatch(r"[1-9][0-9]*", refusal.get("_PID", ""))
            or refusal.get("_UID") != "0"
            or refusal.get("_SYSTEMD_CGROUP") != cgroup
            or refusal.get("_EXE") != "/usr/local/libexec/writ/writ-job-launcher"):
        return {}
    if any(entry is not refusal and entry.get("_SYSTEMD_INVOCATION_ID") == invocation for entry in entries):
        return {}
    return {"root_peer": "refused_before_read", "unit": unit, "invocation": invocation,
            "launcher_pid": refusal["_PID"], "cgroup": cgroup}

def prepare_request(job_id, directory, overrides=None, *, runtime_profile="busybox"):
    request = directory / "request.json"
    request.write_text(json.dumps({
        "contract": "writ-launch/1", "job_id": job_id, "runtime_profile": runtime_profile, "program": "prog",
        "args": [], "env": [["PATH", "/usr/bin:/bin"]],
        "limits": {"wall_time_ms": 20000, "memory_max_bytes": 268435456, "pids_max": 64,
                   "cpu_max_quota_us": 50000, "cpu_max_period_us": 100000, "output_max_bytes": 1048576,
                   "input_max_bytes": 1048576, "file_size_max_bytes": 1048576,
                   "nofile_max": 64, "sigpending_max": 64, **(overrides or {})},
    }))
    request.chmod(0o644)
    return ["/usr/sbin/runuser", "-u", "writ", "--", "/usr/bin/python3", "-EBs", CLIENT,
            "--socket", SOCKET, "--request", request]


def launch(argv):
    completed = subprocess.run(argv, capture_output=True, text=True, check=True, timeout=25)
    return report(completed.stdout)


def report(output):
    lines = [line.split("=", 1) for line in output.splitlines()]
    fields = dict(lines)
    if len(fields) != len(lines):
        raise ValueError("duplicate launcher observations")
    return fields


def successful(result):
    return (result.get("started"), result.get("outcome"), result.get("result_exit_status"),
            result.get("result_populated_zero")) == ("1", "finished", "0", "true")


def residue_refusal(result, finding, *, since=None):
    instance = result.get("instance", "")
    unit = f"writ-job-launcher@{instance}.service"
    if (not UNIT.fullmatch(unit) or result.get("outcome") != "refused:LAUNCH_UNAVAILABLE"
            or result.get("started") != "0" or result.get("peer_uid") != "0"
            or result.get("hello_build") != "release"):
        return False
    freshness = ["--since", f"@{since}"] if since is not None else []
    logs = subprocess.run(
        ["/usr/bin/journalctl", "--no-pager", "-q", "-o", "cat", "-u", unit, "-n", "30", *freshness],
        check=True, capture_output=True, text=True, timeout=5,
    ).stdout
    return f"writ-job-launcher: residue: [{finding}]" in logs.splitlines()


def job_residue_control(binding):
    """Measure launcher refusal for an attempt-local job-owned directory."""
    uid = pwd.getpwnam("writ-job").pw_uid
    gid = pwd.getpwnam("writ-job").pw_gid
    residue = JOBS / ("serial-control-" + binding["run_id"][:16])
    with job(binding, "serial-residue") as argv:
        if not successful(launch(argv)):
            return False
        residue.mkdir(mode=0o700)
        try:
            os.chown(residue, uid, gid)
            start = int(time.time())
            refused = launch(argv)
            detected = (residue.stat().st_uid == uid
                        and residue_refusal(refused, f'JobsEntry("{residue.name}")', since=start))
        finally:
            residue.rmdir()
        return successful(launch(argv)) and detected


def journal_since(start):
    return subprocess.run(
        ["/usr/bin/journalctl", "--no-pager", "-q", "-o", "cat", "-u", "writ-job-launcher@*",
         "--since", f"@{start}"],
        capture_output=True, text=True, check=True, timeout=10,
    ).stdout


@contextmanager
def job(binding, label, program_text="#!/bin/sh\nexit 0\n", *, stdout=False, limits=None,
        runtime_profile="busybox"):
    name = label + "-" + binding["run_id"][:16]
    source = RUN_ROOT / ("run-" + name)
    uid, gid = pwd.getpwnam("writ").pw_uid, grp.getgrnam("writ").gr_gid
    source.mkdir(mode=0o750)
    program = source / "prog"
    try:
        program.write_text(program_text)
        os.chown(source, uid, gid)
        os.chown(program, uid, gid)
        program.chmod(0o640)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as name_dir:
            directory = Path(name_dir)
            directory.chmod(0o755)
            argv = prepare_request(name, directory, limits, runtime_profile=runtime_profile)
            if stdout:
                output = directory / "job.stdout"
                output.touch(mode=0o600)
                os.chown(output, uid, gid)
                yield argv + ["--stdout-file", output], output
            else:
                yield argv
    finally:
        program.unlink(missing_ok=True)
        source.rmdir()


def check_config():
    info = CONFIG.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("launcher configuration is not protected")


def prerequisite_test(binding):
    """Remove only the required config and verify refusal before protocol hello."""
    check_config()
    with job(binding, "prereq") as argv, tempfile.TemporaryDirectory(dir=CONFIG.parent) as directory:
        if not successful(launch(argv)):
            return False
        backup = Path(directory) / CONFIG.name
        start = int(time.time())
        CONFIG.rename(backup)
        try:
            refused = launch(argv)
        finally:
            backup.rename(CONFIG)
        return (refused.get("connected") == "1" and refused.get("hello") == "0"
                and refused.get("started") == "0" and refused.get("outcome") == "closed"
                and "configuration: No such file or directory" in journal_since(start)
                and successful(launch(argv)))


def pin_test(binding):
    check_config()
    original = CONFIG.read_bytes()
    config = json.loads(original)
    profile, = (item for item in config["runtime_profiles"] if item["id"] == "busybox")
    pin = profile["digest"]
    if not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("unexpected runtime digest")
    profile["digest"] = ("0" if pin[0] != "0" else "1") + pin[1:]
    with job(binding, "pin") as argv:
        if not successful(launch(argv)):
            return False
        start = int(time.time())
        try:
            CONFIG.write_text(json.dumps(config))
            refused = launch(argv)
        finally:
            CONFIG.write_bytes(original)
        return (refused.get("started") == "0" and refused.get("outcome") == "refused:LAUNCH_UNAVAILABLE"
                and "runtime profile manifest differs from the pinned digest" in journal_since(start)
                and successful(launch(argv)))


def populated(path):
    try:
        events = dict(line.split() for line in (path / "cgroup.events").read_text().splitlines())
    except FileNotFoundError:
        return False
    if events.get("populated") not in ("0", "1"):
        raise ValueError("unrecognized cgroup inventory")
    return events["populated"] == "1"


def cancellation_diagnostic(binding):
    with job(binding, "cancel", "#!/bin/sh\nsleep 12\n") as argv:
        observed = launch(argv + ["--mode", "cancel-after-started"])
        instance = observed.get("instance", "")
        unit = f"writ-job-launcher@{instance}.service"
        if not UNIT.fullmatch(unit) or not (SLICE.is_dir() and JOBS.is_dir()):
            return False
        return (
            (observed.get("started"), observed.get("outcome"), observed.get("result_reason"),
             observed.get("result_populated_zero")) == ("1", "finished", "cancelled", "true")
            and not populated(SLICE / unit)
            and not os.path.lexists(JOBS / ("job-" + instance))
        )


def job_canary(workspace, expected):
    """Read only the small liveness file, without following job-controlled links."""
    descriptors = []
    try:
        for path in (workspace, "work"):
            descriptors.append(os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW,
                                       dir_fd=descriptors[-1] if descriptors else None))
        descriptor = os.open("m5a12-live", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                             dir_fd=descriptors[-1])
        descriptors.append(descriptor)
        file_info = os.fstat(descriptor)
        return (stat.S_ISREG(file_info.st_mode) and file_info.st_size == len(expected)
                and os.read(descriptor, len(expected) + 1) == expected)
    except OSError:
        return False
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def supervisor_crash_test(binding):
    """Kill the exact launcher instance after the disposable job proves it ran."""
    if not (SLICE.is_dir() and JOBS.is_dir()) or any(SLICE.glob("writ-job-launcher@*.service")):
        return False
    # The job writes through its own work directory. This is a liveness
    # canary, and the host independently inspects the expected cgroup.
    run_id = binding["run_id"]
    if not re.fullmatch("[a-f0-9]{64}", run_id):
        raise ValueError("invalid attempt binding")
    program = f"#!/bin/sh\nprintf '%s\\n' {run_id} > ./m5a12-live\nsleep 18\n"
    with job(binding, "crash", program) as argv, subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    ) as client:
        try:
            cutoff = time.monotonic() + 8
            while time.monotonic() < cutoff and client.poll() is None:
                candidates = list(SLICE.glob("writ-job-launcher@*.service"))
                if len(candidates) != 1:
                    time.sleep(0.05)
                    continue
                group = candidates[0]
                identity = UNIT.fullmatch(group.name)
                if identity is None:
                    return False
                workspace = JOBS / ("job-" + identity[1])
                if job_canary(workspace, (run_id + "\n").encode("ascii")) and populated(group / "job"):
                    break
                time.sleep(0.05)
            else:
                return False
            subprocess.run(
                ["/usr/bin/systemctl", "kill", "--kill-whom=main", "--signal=SIGKILL", group.name],
                check=True, timeout=10,
            )
            output, _ = client.communicate(timeout=15)
            result = report(output)
            if result.get("instance") != identity[1] or result.get("started") != "1" or result.get("outcome") != "closed":
                return False
            cutoff = time.monotonic() + 5
            while populated(group) and time.monotonic() < cutoff:
                time.sleep(0.05)
            # Do not sweep or repair product residue. Its presence is a failed test.
            if populated(group) or os.path.lexists(workspace):
                return False
        finally:
            if client.poll() is None:
                client.kill()
    with job(binding, "recover") as argv:
        return successful(launch(argv))
