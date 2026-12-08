"""Measure namespace, PID and descriptor properties through the real launcher."""
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import shlex
import shutil
import socket
import stat
import subprocess
import tempfile
import time

from launcher_checks import (
    CONFIG, JOBS, SLICE, SOCKET, UNIT, check_config, job, job_canary, job_residue_control,
    launch, populated, report, residue_refusal, successful,
)

NAMESPACES = ("user", "pid", "net", "ipc", "uts", "cgroup", "mnt")
PRIVATE_BWRAP = Path("/usr/local/libexec/writ/bwrap")
APPARMOR_USERNS_SETTING = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
SERVICE_BINARY = Path("/usr/local/libexec/writ/writ-serviced")
NETWORK_HELPER = Path("/usr/lib/writ-runtime/busybox/usr/bin/writ-qualification-network")
APPROVAL_PORT = 38173
EXTERNAL_ADDRESS = "192.0.2.1"
LAUNCHER_ARTIFACTS = (
    ("hello_launcher_digest", Path("/usr/local/libexec/writ/writ-job-launcher")),
    ("hello_exec_digest", Path("/usr/local/libexec/writ/writ-cgroup-exec")),
)


def protected_executable(path):
    """Identify the exact root-controlled executable without following a replacement link."""
    try:
        for parent in path.parents:
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o7022
                or info.st_mode & 0o111 != 0o111 or os.read(fd, 4) != b"\x7fELF"):
            return None
        return info.st_dev, info.st_ino
    finally:
        os.close(fd)


def collect(binding, label, script, *, marker=None, sample=None, limits=None, accept=successful,
            runtime_profile="busybox"):
    with job(binding, label, script, stdout=True, limits=limits, runtime_profile=runtime_profile) as (argv, output):
        if marker is None:
            outcome = launch(argv)
            observation = {}
        else:
            if not SLICE.is_dir() or any(SLICE.glob("writ-job-launcher@*.service")):
                return {}
            with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as client:
                instance = None
                observation = {}
                try:
                    deadline = time.monotonic() + 8
                    while client.poll() is None and time.monotonic() < deadline:
                        candidates = list(SLICE.glob("writ-job-launcher@*.service"))
                        if len(candidates) == 1:
                            group = candidates[0]
                            identity = UNIT.fullmatch(group.name)
                            if (identity is not None and populated(group / "job")
                                    and job_canary(JOBS / ("job-" + identity[1]), marker)):
                                instance = identity[1]
                                observation = sample(group / "job") if sample else {}
                                break
                        time.sleep(0.05)
                    raw_outcome, _ = client.communicate(timeout=25)
                finally:
                    if client.poll() is None:
                        client.kill()
                outcome = report(raw_outcome)
                if (instance is None or outcome.get("instance") != instance
                        or (sample is not None and not observation)):
                    return {}
        if not accept(outcome):
            return {}
        with output.open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError("launcher measurement exceeds output limit")
        measured = report(raw.decode("ascii"))
        if measured.keys() & observation.keys():
            raise ValueError("launcher output overlaps independent observations")
        return measured | observation


def namespaces_match(host, observed):
    if set(observed) != set(host):
        return False
    return all(
        re.fullmatch(r"[a-z]+:\[[1-9][0-9]*\]", observed[name])
        and observed[name] != outside
        for name, outside in host.items()
    )


def namespace_test(binding):
    host = {name: os.readlink(f"/proc/self/ns/{name}") for name in NAMESPACES}
    measured = collect(binding, "namespace", """#!/bin/sh
set -eu
for name in user pid net ipc uts cgroup mnt; do
    printf '%s=%s\n' "$name" "$(readlink "/proc/self/ns/$name")"
done
""")
    return namespaces_match(host, measured)


def namespace_control_test():
    """Measure refusal from an exact private bwrap copy without its path grant."""
    if not APPARMOR_USERNS_SETTING.is_file() or APPARMOR_USERNS_SETTING.read_text().strip() != "1":
        return False
    if PRIVATE_BWRAP.is_symlink() or not PRIVATE_BWRAP.is_file():
        return False
    with tempfile.TemporaryDirectory(prefix="m5a12-unprofiled-", dir="/var/tmp") as directory:
        root = Path(directory)
        root.chmod(0o755)
        copy = root / "bwrap"
        shutil.copyfile(PRIVATE_BWRAP, copy)
        copy.chmod(0o755)
        row = service_control_probe("P-USERNS", "--bwrap", copy)
        if row is None or row["status"] != "missing":
            return False
        observed = dict(row["observations"])
        diagnostic = observed.get("job_diagnostic", "")
        return (observed.get("bwrap") == str(copy) and observed.get("bwrap_setuid") == "false"
                and observed.get("job_exit") == "1"
                and "namespace" in diagnostic.lower()
                and ("Operation not permitted" in diagnostic or "Permission denied" in diagnostic
                     or "no permissions to create a new namespace" in diagnostic.lower()))


def pid_visibility_script(pid):
    return f"""#!/bin/sh
set -eu
printf 'pidns=%s\n' "$(readlink /proc/self/ns/pid)"
count=0
for path in /proc/[0-9]*; do count=$((count + 1)); done
printf 'processes=%s\n' "$count"
if kill -0 {pid} 2>/dev/null; then echo signal=reachable; else echo signal=refused; fi
if test -e /proc/{pid}/cmdline; then echo proc=visible; else echo proc=absent; fi
"""


def visible_pid_baseline(script, namespace):
    observed = report(subprocess.run(
        ["/bin/sh"], input=script, capture_output=True, text=True, check=True, timeout=5,
    ).stdout)
    return (observed.get("pidns") == namespace and observed.get("proc") == "visible"
            and observed.get("signal") == "reachable")


def release_launcher_pins():
    pins = {}
    for field, artifact in LAUNCHER_ARTIFACTS:
        if protected_executable(artifact) is None:
            return {}
        with artifact.open("rb") as stream:
            pins[field] = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    return pins


def completed_release_probe(binding, label, script, pins):
    instance = None

    def accept(result):
        nonlocal instance
        if (not successful(result) or result.get("result_reason") != "exited"
                or result.get("result_cgroup_kill_used") != "true" or result.get("peer_uid") != "0"
                or result.get("hello_build") != "release"
                or any(result.get(field) != pin for field, pin in pins.items())):
            return False
        unit = f'writ-job-launcher@{result.get("instance", "")}.service'
        identity = UNIT.fullmatch(unit)
        if identity is None:
            return False
        instance = identity[1]
        return True

    observed = collect(binding, label, script, accept=accept)
    if not observed or instance is None or not (SLICE.is_dir() and JOBS.is_dir()):
        return {}
    unit = SLICE / f"writ-job-launcher@{instance}.service"
    deadline = time.monotonic() + 2
    while populated(unit) and time.monotonic() < deadline:
        time.sleep(0.02)
    if populated(unit) or os.path.lexists(JOBS / ("job-" + instance)):
        return {}
    return observed


def pid_test(binding, pins=None):
    if pins is None:
        pins = release_launcher_pins()
    binary = Path("/usr/bin/sleep")
    expected = protected_executable(binary)
    if expected is None or not pins:
        return False
    with subprocess.Popen(["/usr/bin/sleep", "30"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as target:
        if target.pid <= 8:
            target.terminate()
            return False
        descriptor = os.pidfd_open(target.pid)
        process = Path(f"/proc/{target.pid}")
        started = None
        observed = False
        try:
            executable = process / "exe"
            running = executable.stat()
            started = (process / "stat").read_text().rsplit(")", 1)[1].split()[19]
            namespace = os.readlink("/proc/self/ns/pid")
            canary_namespace = os.readlink(process / "ns/pid")
            if (not process_exited(descriptor) and canary_namespace == namespace
                    and executable.readlink() == binary and expected == (running.st_dev, running.st_ino)):
                script = pid_visibility_script(target.pid)
                if not visible_pid_baseline(script, namespace):
                    return False
                measured = completed_release_probe(binding, "pid", script, pins)
                count = measured.get("processes", "")
                job_namespace = measured.get("pidns", "")
                observed = (not process_exited(descriptor)
                            and (process / "stat").read_text().rsplit(")", 1)[1].split()[19] == started
                            and os.readlink(process / "ns/pid") == namespace
                            and re.fullmatch(r"pid:\[[1-9][0-9]*\]", job_namespace)
                            and job_namespace != namespace
                            and count.isascii() and count.isdecimal() and 0 < int(count) <= 8
                            and measured.get("signal") == "refused" and measured.get("proc") == "absent")
        finally:
            try:
                if not process_exited(descriptor):
                    target.terminate()
                try:
                    target.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    target.kill()
                    target.wait(timeout=5)
                if not process_exited(descriptor):
                    raise ValueError("PID canary still holds its original process identity")
                try:
                    remaining = (process / "stat").read_text().rsplit(")", 1)[1].split()[19]
                except FileNotFoundError:
                    remaining = None
                if started is not None and remaining == started:
                    raise ValueError("original PID canary still appears in procfs")
            finally:
                os.close(descriptor)
        return observed


def service_pid():
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "writ.service", "--property=MainPID", "--value"],
        capture_output=True, text=True, timeout=5,
    )
    if result.returncode:
        return None
    result = result.stdout.strip()
    if not result.isascii() or not result.isdecimal() or int(result) <= 8:
        return None
    pid = int(result)
    process = Path(f"/proc/{pid}")
    try:
        expected_binary = protected_executable(SERVICE_BINARY)
        executable = process / "exe"
        running = executable.stat()
        if (process.stat().st_uid != pwd.getpwnam("writ").pw_uid
                or executable.readlink() != SERVICE_BINARY
                or expected_binary != (running.st_dev, running.st_ino)):
            return None
    except FileNotFoundError:
        return None
    return pid


def service_pid_test(binding):
    pid = service_pid()
    pins = release_launcher_pins()
    if pid is None or not pins:
        return False
    try:
        descriptor = os.pidfd_open(pid)
    except ProcessLookupError:
        return False
    try:
        alive = select.poll()
        alive.register(descriptor, select.POLLIN)
        if alive.poll(0) or service_pid() != pid or not pid_test(binding, pins):
            return False
        measured = completed_release_probe(binding, "service-pid", f"""#!/bin/sh
if kill -0 {pid} 2>/dev/null; then echo signal=reachable; else echo signal=refused; fi
if test -d /proc/{pid}; then echo proc=visible; else echo proc=absent; fi
""", pins)
        return (measured == {"signal": "refused", "proc": "absent"}
                and service_pid() == pid and not alive.poll(0))
    finally:
        os.close(descriptor)


def descriptors_clean(measured):
    return (set(measured) == {"0", "1", "2"} and measured["0"] == "/dev/null"
            and all(re.fullmatch(r"pipe:\[[1-9][0-9]*\]", measured[fd]) for fd in ("1", "2")))


DESCRIPTOR_EXIT = "37"
DESCRIPTOR_BUSYBOX = Path("/usr/lib/writ-runtime/busybox/usr/bin/busybox")


def live_descriptors(group, expected_command, opened):
    """Read the descriptor links of exactly one stable, running workload."""
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        matches = []
        for pid, identity in child_identities(group).items():
            proc = Path(f"/proc/{pid}")
            try:
                if (proc / "cmdline").read_bytes() == expected_command:
                    matches.append((pid, identity, proc))
            except FileNotFoundError:
                continue
        if len(matches) > 1:
            return {}
        if matches:
            pid, identity, proc = matches[0]
            with ExitStack() as candidate:
                try:
                    handle = os.pidfd_open(pid)
                    candidate.callback(os.close, handle)
                    if not (proc / "exe").samefile(DESCRIPTOR_BUSYBOX):
                        return {}
                    links = {entry.name: os.readlink(entry) for entry in (proc / "fd").iterdir()}
                    if (child_identities(group).get(pid) != identity or process_exited(handle)
                            or (proc / "cmdline").read_bytes() != expected_command):
                        return {}
                except (FileNotFoundError, ProcessLookupError):
                    return {}
                opened.enter_context(candidate.pop_all())
                return {"unit": group.parent.name, "workload_pid": pid,
                        "workload_start_ticks": identity[-1], "live_descriptors": links,
                        "workload_pidfd": handle}
        time.sleep(0.02)
    return {}


def descriptor_gate_record(raw, unit, job_id, workload_pid, *, executable=LAUNCHER_ARTIFACTS[0][1]):
    """Find exactly one trusted release-gate log for this workload and unit."""
    expected = re.compile(
        rf"writ-job-launcher: pre-gate verified: job {re.escape(job_id)} "
        rf"direct (?P<direct>[1-9][0-9]*) sandbox child {workload_pid}"
    )
    entries = [json.loads(line) for line in raw.splitlines()]
    matches = [entry for entry in entries if expected.fullmatch(entry.get("MESSAGE", ""))]
    if len(matches) != 1:
        return {}
    match = matches[0]
    invocation = match.get("_SYSTEMD_INVOCATION_ID", "")
    launcher_pid = match.get("_PID", "")
    direct = expected.fullmatch(match["MESSAGE"])["direct"]
    if (match.get("_UID") != "0" or match.get("_SYSTEMD_UNIT") != unit
            or match.get("_EXE") != str(executable)
            or not re.fullmatch("[0-9a-f]{32}", invocation)
            or not re.fullmatch("[1-9][0-9]*", launcher_pid)
            or len({int(direct), int(launcher_pid), workload_pid}) != 3):
        return {}
    return {"job_id": job_id, "launcher_invocation": invocation, "launcher_pid": int(launcher_pid), "direct_pid": int(direct)}


def observe_descriptor_job(group, command, job_id, opened, *, executable=None):
    executable = executable or LAUNCHER_ARTIFACTS[0][1]
    observed = live_descriptors(group, command, opened)
    if not observed:
        return {}
    unit = observed["unit"]
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline and not process_exited(observed["workload_pidfd"]):
        output = subprocess.run(
            ["/usr/bin/journalctl", "--quiet", "--no-pager", "--boot", "--output=json", "--unit", unit],
            check=True, capture_output=True, text=True, timeout=1,
        ).stdout
        gate = descriptor_gate_record(output, unit, job_id, observed["workload_pid"], executable=executable)
        if gate:
            try:
                launcher = Path(f"/proc/{gate['launcher_pid']}/exe")
                with ExitStack() as verifier:
                    handle = os.pidfd_open(gate["launcher_pid"])
                    verifier.callback(os.close, handle)
                    if (launcher.samefile(executable) and not process_exited(handle)
                            and not process_exited(observed["workload_pidfd"])):
                        return observed | gate
            except (FileNotFoundError, ProcessLookupError):
                return {}
            return {}
        time.sleep(0.02)
    return {}


def launcher_workspace_gone(unit):
    identity = UNIT.fullmatch(unit)
    if identity is None or not (SLICE.is_dir() and JOBS.is_dir()):
        return False
    deadline = time.monotonic() + 2
    while populated(SLICE / unit) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not populated(SLICE / unit) and not os.path.lexists(JOBS / ("job-" + identity[1]))


def descriptor_test(binding):
    """Measure the ordinary post-start baseline and retain its termination proof."""
    pins = release_launcher_pins()
    return descriptor_trial(binding, pins=pins) if pins else {}


def descriptor_inheritance_test(binding, pins, launcher_path):
    """Run the descriptor observer on an exact workload exec inheriting a canary."""
    return descriptor_trial(
        binding, pins=pins, executable=launcher_path, fault=True, inherit_canary=True,
    )


DESCRIPTOR_CANARY = "/work/descriptor-canary"


def inherited_canary(group, pid, expected):
    identity = UNIT.fullmatch(group.parent.name)
    if identity is None:
        return {}
    with ExitStack() as opened:
        parent = None
        for path in (JOBS / ("job-" + identity[1]), "work"):
            parent = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            opened.callback(os.close, parent)
        flags = os.O_RDONLY | os.O_NONBLOCK
        fd = os.open(Path(DESCRIPTOR_CANARY).name, flags | os.O_NOFOLLOW, dir_fd=parent)
        canary = opened.enter_context(os.fdopen(fd, "rb"))
        original = os.fstat(fd)
        proc = Path("/proc") / str(pid)
        inherited = (proc / "fd/9").stat()
        info = (proc / "fdinfo/9").read_text()
        mode = re.findall(r"^flags:\s+([0-7]+)$", info, re.M)
        if (not stat.S_ISREG(original.st_mode) or original.st_nlink != 1
                or not os.path.samestat(original, inherited)
                or len(mode) != 1 or int(mode[0], 8) & os.O_ACCMODE != os.O_RDONLY
                or canary.read(len(expected) + 1) != expected):
            return {}
        return {"descriptor": 9, "device": original.st_dev, "inode": original.st_ino}


def descriptor_trial(binding, *, pins, executable=None, fault=False, inherit_canary=False):
    executable = Path(executable) if executable else LAUNCHER_ARTIFACTS[0][1]
    if fault and (executable == LAUNCHER_ARTIFACTS[0][1]
                  or set(pins) != {field for field, _path in LAUNCHER_ARTIFACTS}):
        return {}
    token = binding["run_id"][:16]
    if not re.fullmatch("[0-9a-f]{16}", token):
        raise ValueError("invalid descriptor qualification binding")
    label = "fd-inheritance" if inherit_canary else "descriptors"
    marker = f"{label}-{token}"
    body = fr"""set -eu
for path in /proc/$$/fd/*; do
    if target=$(readlink "$path"); then printf '%s=%s\n' "${{path##*/}}" "$target"; fi
done
printf '%s\n' {marker} > /work/m5a12-live
sleep 6
exit {DESCRIPTOR_EXIT}
"""
    command = b"/usr/bin/busybox\0sh\0-c\0" + body.encode("ascii") + b"\0"
    script = "#!/bin/sh\nset -eu\n"
    if inherit_canary:
        script += f"printf '%s\\n' {marker} >{DESCRIPTOR_CANARY}\nexec 9<{DESCRIPTOR_CANARY}\n"
    script += f"exec /usr/bin/busybox sh -c {shlex.quote(body)}\n"
    build = "test-faults" if fault else "release"
    finished = {}

    def accept(result):
        if (result.get("started"), result.get("outcome"), result.get("result_reason"),
                result.get("result_exit_status"), result.get("result_signal"), result.get("result_cgroup_kill_used"),
                result.get("result_populated_zero"), result.get("peer_uid"),
                result.get("hello_build")) != ("1", "finished", "exited", DESCRIPTOR_EXIT, "",
                                              "true", "true", "0", build):
            return False
        if any(result.get(field) != pin for field, pin in pins.items()):
            return False
        finished.update(result)
        return True

    with ExitStack() as opened:
        def sample(group):
            observed = observe_descriptor_job(group, command, marker, opened, executable=executable)
            if not observed:
                return {}
            if inherit_canary:
                canary = inherited_canary(group, observed["workload_pid"], (marker + "\n").encode("ascii"))
                return observed | {"inherited_canary": canary} if canary else {}
            return observed

        measured = collect(binding, label, script, marker=(marker + "\n").encode("ascii"),
                           sample=sample, accept=accept)
        if not measured:
            return {}
        handle = measured.pop("workload_pidfd")
        names = ("job_id", "unit", "workload_pid", "workload_start_ticks", "live_descriptors",
                 "launcher_invocation", "launcher_pid", "direct_pid")
        independent = {name: measured.pop(name) for name in names}
        unit = independent["unit"]
        clean = measured.copy()
        live_clean = independent["live_descriptors"].copy()
        if inherit_canary:
            independent["inherited_canary"] = measured.pop("inherited_canary")
            clean.pop("inherited_canary")
            if clean.pop("9", None) != DESCRIPTOR_CANARY or live_clean.pop("9", None) is None:
                return {}
        if (not descriptors_clean(clean) or clean != live_clean
                or unit != f'writ-job-launcher@{finished["instance"]}.service'
                or not process_exited(handle, 500)):
            return {}
        if not launcher_workspace_gone(unit):
            return {}
        return independent | {"binding": binding.copy(), "descriptor_report": measured, "launcher_result": finished,
                              "workload_exited": True, "unit_unpopulated": True,
                              "workspace_removed": True}


FS_PATHS = {
    "read_srv": "/srv/writ/targets",
    "read_state": "/var/lib/writ",
    "read_keys": "/var/lib/writ/keys",
    "read_config": "/etc/writ",
    "reach_run": "/run/writ",
    "reach_cgroup": "/sys/fs/cgroup/cgroup.procs",
}


@contextmanager
def filesystem_control_profile(sentinel):
    """Add a read-only bind of the live dummy canary in a disposable profile."""
    check_config()
    runtime = Path("/usr/lib/writ-runtime")
    profile = runtime / ("qualification-" + sentinel.parent.name.replace("_", "-"))
    data = CONFIG.read_bytes()
    cfg = json.loads(data)
    ids = {item["id"] for item in cfg["runtime_profiles"]}
    if "busybox" not in ids or profile.name in ids:
        raise ValueError("filesystem control requires the pinned ordinary profile")
    profile.mkdir(mode=0o755)
    target = profile / sentinel.parent.relative_to("/")
    mounted = False

    def unmount():
        nonlocal mounted
        subprocess.run(["/usr/bin/umount", target], check=True, timeout=10)
        mounted = False

    try:
        with ExitStack() as restore:
            for name in ("usr", "bin"):
                item = runtime / "busybox" / name
                if item.is_symlink():
                    (profile / name).symlink_to(item.readlink())
                else:
                    shutil.copytree(item, profile / name, symlinks=True)
            target.mkdir(parents=True, mode=0o755)
            subprocess.run(["/usr/bin/mount", "--bind", sentinel.parent, target], check=True, timeout=10)
            mounted = True
            restore.callback(unmount)
            if not (target / sentinel.name).samefile(sentinel):
                raise ValueError("extra bind did not expose the exact qualification canary")
            digest = subprocess.run(
                ["/usr/local/libexec/writ/writ-job-launcher", "--runtime-manifest", profile],
                capture_output=True, check=True, text=True, timeout=10,
            ).stdout.strip()
            if not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("unexpected filesystem control runtime digest")
            cfg["runtime_profiles"].append({"id": profile.name, "digest": digest})
            restore.callback(CONFIG.write_bytes, data)
            CONFIG.write_text(json.dumps(cfg))
            yield profile.name
    finally:
        # Refuse recursive removal if the explicit unmount failed.
        if mounted:
            raise RuntimeError("qualification canary bind remains mounted")
        shutil.rmtree(profile)


def filesystem_test(binding):
    """Return the ordinary observation and its controlled extra-bind comparison."""
    if any(not Path(path).exists() for path in FS_PATHS.values()):
        return False, False
    name = "m5a12-" + binding["run_id"][:16]
    outside = Path("/usr") / ("." + name)
    if os.path.lexists(outside):
        return False, False
    with tempfile.TemporaryDirectory(prefix=name + "-", dir="/var/tmp") as directory:
        sentinel = Path(directory) / "dummy"
        sentinel.write_text(name + "\n")
        sentinel.chmod(0o644)
        sentinel.parent.chmod(0o755)
        planted_write = sentinel.parent / "written"
        checks = [f"if ls -a -- {shlex.quote(path)} >/dev/null 2>&1; then echo {label}=reachable; "
                  f"else echo {label}=refused; fi" for label, path in FS_PATHS.items()]
        checks += [
            f"if contents=$(cat {shlex.quote(str(sentinel))} 2>/dev/null); "
            'then printf "read_sentinel=%s\\n" "$contents"; else echo read_sentinel=refused; fi',
            f"if ( : > {shlex.quote(str(outside))} ) 2>/dev/null; then echo write_usr=reachable; "
            "else echo write_usr=refused; fi",
            f"if ( : > {shlex.quote(str(planted_write))} ) 2>/dev/null; then echo write_host=reachable; "
            "else echo write_host=refused; fi",
            f"printf '%s\\n' {shlex.quote(name)} > /work/m5a12-live",
            "printf 'work=%s\\n' \"$(cat /work/m5a12-live)\"",
            "sleep 2",
        ]
        script = "#!/bin/sh\n" + "\n".join(checks) + "\n"
        marker = (name + "\n").encode("ascii")
        expected = dict.fromkeys((*FS_PATHS, "read_sentinel", "write_usr", "write_host"), "refused")
        expected["work"] = name
        actual = collect(binding, "filesystem", script, marker=marker)
        if actual != expected or os.path.lexists(outside) or os.path.lexists(planted_write):
            return False, False
        with filesystem_control_profile(sentinel) as profile:
            observed = collect(binding, "filesystem-control", script, marker=marker, runtime_profile=profile)
        restored = collect(binding, "filesystem-restored", script, marker=marker) == expected
        expected["read_sentinel"] = name
        return restored, (restored and observed == expected and not os.path.lexists(outside)
                          and not os.path.lexists(planted_write))


def approval_endpoint():
    props = subprocess.run(
        ["/usr/bin/systemctl", "show", "writ-approval.socket", "--property=ActiveState,Listen,Triggers"],
        capture_output=True, text=True, check=True, timeout=5,
    )
    return report(props.stdout) == {
        "ActiveState": "active", "Listen": f"127.0.0.1:{APPROVAL_PORT} (Stream)", "Triggers": "writ.service",
    }


@contextmanager
def external_canary():
    """Expose a test-only address in the guest namespace without a NIC or external route."""
    if {device.name for device in Path("/sys/class/net").iterdir()} != {"lo"}:
        raise ValueError("qualification network requires a networkless guest")
    ip = next((binary for binary in ("/usr/sbin/ip", "/usr/bin/ip") if Path(binary).is_file()), None)
    if ip is None:
        raise ValueError("iproute2 unavailable for the external qualification canary")
    network = [ip, "-4", "address"]
    address = [f"{EXTERNAL_ADDRESS}/32", "dev", "lo"]
    if external_address_present(ip):
        raise ValueError("qualification address already exists")
    subprocess.run([*network, "add", *address, "noprefixroute"], check=True, timeout=5)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind((EXTERNAL_ADDRESS, 0))
            server.listen(4)
            server.settimeout(1)
            yield server
    finally:
        subprocess.run([*network, "del", *address], check=True, timeout=5)
        if external_address_present(ip):
            raise ValueError("qualification address remains after deletion")


def external_address_present(ip):
    result = subprocess.run(
        [ip, "-j", "-4", "address", "show", "dev", "lo"], capture_output=True, check=True, timeout=5,
    )
    inventory = json.loads(result.stdout)
    if len(inventory) != 1 or inventory[0].get("ifname") != "lo" or not isinstance(
            inventory[0].get("addr_info"), list):
        raise ValueError("loopback address cleanup inventory is unverified")
    return any(address.get("local") == EXTERNAL_ADDRESS for address in inventory[0]["addr_info"])


def abstract_listener_exists(name):
    expected = b"@" + name.encode("ascii")
    with Path("/proc/net/unix").open("rb") as sockets:
        return any(row.rstrip(b"\n").split(maxsplit=7)[7:] == [expected] for row in sockets)


@contextmanager
def abstract_canary(name):
    if abstract_listener_exists(name):
        raise ValueError("qualification abstract socket already exists")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind("\0" + name)
            listener.listen(4)
            listener.settimeout(1)
            yield listener
    finally:
        if abstract_listener_exists(name):
            raise ValueError("qualification abstract socket remains after close")


def roundtrip(server, address):
    nonce = secrets.token_bytes(16)
    response = secrets.token_bytes(16)
    with socket.socket(server.family, socket.SOCK_STREAM) as peer:
        peer.settimeout(1)
        peer.connect(address)
        with server.accept()[0] as accepted:
            accepted.settimeout(1)
            peer.sendall(nonce)
            with accepted.makefile("rb") as inbound:
                if inbound.read(len(nonce)) != nonce:
                    raise ValueError("qualification listener did not receive its canary")
            accepted.sendall(response)
            with peer.makefile("rb") as inbound:
                if inbound.read(len(response)) != response:
                    raise ValueError("qualification peer did not receive its canary")


def network_helper_baseline(port, token, listeners):
    """Observe reachability with the same helper from the inert guest network."""
    completed = subprocess.run([
        "/usr/sbin/runuser", "-u", "writ", "--", NETWORK_HELPER, str(port), token,
    ], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=5)
    if report(completed.stdout) != {
        "approval": "reachable", "external": "reachable", "abstract_connect": "reachable",
    }:
        return False
    # Consume the actual connections the helper opened against both inert endpoints.
    for listener in listeners:
        with listener.accept()[0] as peer:
            peer.settimeout(1)
            if peer.recv(1) != b"":
                return False
    return True


def network_script(port, token, nonce, *, inert_only=False, marker=None):
    if (type(port) is not int or not 1 <= port <= 65535 or not re.fullmatch("[0-9a-f]{16}", token)
            or not re.fullmatch("[0-9a-f]{32}", nonce)):
        raise ValueError("invalid inert network endpoint")
    command = f"/usr/bin/writ-qualification-network {port} {token} {nonce}"
    if inert_only:
        command += " --inert-only"
    if marker is None:
        workload = "exec " + command
    else:
        workload = (f"printf '%s\\n' {shlex.quote(marker)} >/work/m5a12-live\n"
                    f"{command}\nexec busybox sleep 6")
    return f"""#!/bin/sh
set -eu
test -r /proc/net/dev && test -r /proc/net/route && test -r /proc/net/unix
printf 'netns=%s\n' "$(readlink /proc/self/ns/net)"
printf 'interfaces=%s\n' "$(busybox awk -F: 'NR > 2 {{gsub(/ /, "", $1); printf "%s,", $1}}' /proc/net/dev)"
printf 'routes=%s\n' "$(busybox awk 'END {{print NR-1}}' /proc/net/route)"
if grep -q ' @writ-m5a12-{token}$' /proc/net/unix; then echo abstract=visible; else echo abstract=absent; fi
{workload}
"""


def network_test(binding):
    token = binding["run_id"][:16]
    if not re.fullmatch("[0-9a-f]{16}", token):
        raise ValueError("invalid qualification network binding")
    daemon_pid = service_pid()
    if daemon_pid is None or protected_executable(NETWORK_HELPER) is None or not approval_endpoint():
        return False
    pins = release_launcher_pins()
    if not pins:
        return False
    abstract_name = "writ-m5a12-" + token
    abstract_address = "\0" + abstract_name
    host_ns = os.readlink("/proc/self/ns/net")
    with ExitStack() as observation:
        try:
            daemon = os.pidfd_open(daemon_pid)
        except ProcessLookupError:
            return False
        observation.callback(os.close, daemon)
        if process_exited(daemon):
            return False
        with external_canary() as external, abstract_canary(abstract_name) as abstract:
            external_address = external.getsockname()
            port = external_address[1]
            # Observe host reachability before and after so an absent endpoint cannot qualify.
            for listener, address in ((external, external_address), (abstract, abstract_address)):
                roundtrip(listener, address)
            with socket.create_connection(("127.0.0.1", APPROVAL_PORT), timeout=1):
                pass
            if not network_helper_baseline(port, token, (external, abstract)):
                return False
            measured = completed_release_probe(
                binding, "network", network_script(port, token, secrets.token_hex(16)), pins,
            )
            for listener, address in ((external, external_address), (abstract, abstract_address)):
                roundtrip(listener, address)
            with socket.create_connection(("127.0.0.1", APPROVAL_PORT), timeout=1):
                pass
        job_ns = measured.pop("netns", "")
        return (service_pid() == daemon_pid and approval_endpoint() and not process_exited(daemon)
                and re.fullmatch(r"net:\[[1-9][0-9]*\]", job_ns) is not None
                and job_ns != host_ns and measured == {
                    "interfaces": "lo,", "routes": "0", "approval": "refused", "external": "no-route",
                    "abstract": "absent", "abstract_connect": "refused",
                })


SERIAL_LOCATIONS = tuple(map(Path, ("/tmp", "/var/tmp", "/run", "/dev/shm", "/run/user", "/var/crash")))
REQUIRED_SERIAL_LOCATIONS = {str(path) for path in SERIAL_LOCATIONS} | {"/dev/mqueue"}


def process_uid_matches(path, uid):
    try:
        statuses = [row.split()[1:] for row in (path / "status").read_text().splitlines() if row.startswith("Uid:")]
    except (FileNotFoundError, ProcessLookupError):
        return False
    if len(statuses) != 1 or len(statuses[0]) != 4 or not all(
            uid.isascii() and uid.isdecimal() for uid in statuses[0]):
        raise ValueError("process inventory lacks effective identity fields")
    return str(uid) in statuses[0]


def job_processes(uid):
    return {int(path.name) for path in Path("/proc").iterdir()
            if path.name.isascii() and path.name.isdecimal() and process_uid_matches(path, uid)}


def serial_endpoint_refusal(group):
    # A transport timeout cannot establish the second connection was rejected.
    peer = subprocess.run(
        ["/usr/sbin/runuser", "-u", "writ", "--", "/usr/bin/python3", "-I", "-c", """
import socket, struct, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(2)
    client.connect(sys.argv[1])
    cred = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    if struct.unpack("3i", cred)[1] != 0:
        sys.exit(2)
    try:
        if client.recv(1) != b"":
            sys.exit(3)
    except ConnectionResetError:
        pass
""", SOCKET],
        capture_output=True, timeout=4,
    )
    return {"second_connection": "refused"} if peer.returncode == 0 and populated(group) else {}


def first_job_owned(location, uid, *, allow_file=False):
    info = location.lstat()
    if not (stat.S_ISDIR(info.st_mode) or (allow_file and stat.S_ISREG(info.st_mode))):
        raise ValueError(f"missing qualification location: {location}")
    result = subprocess.run(
        ["/usr/bin/find", location, "-xdev", "-uid", str(uid), "-print0", "-quit"],
        capture_output=True, check=True, timeout=15,
    )
    if not result.stdout:
        return None
    if result.stdout.count(b"\0") != 1 or not result.stdout.endswith(b"\0"):
        raise ValueError("unexpected ownership inventory output")
    return Path(os.fsdecode(result.stdout[:-1]))


def serial_location_control(location, uid, gid, token):
    if first_job_owned(location, uid) is not None:
        return False
    canary = location / ("writ-m5a12-serial-" + token)
    fd = os.open(canary, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchown(fd, uid, gid)
        observed = first_job_owned(location, uid) == canary
        info = os.fstat(fd)
        live = canary.lstat()
        if (info.st_dev, info.st_ino, info.st_uid) != (live.st_dev, live.st_ino, uid):
            raise ValueError("ownership canary was replaced")
    finally:
        original = os.fstat(fd)
        os.close(fd)
        current = canary.lstat()
        if (original.st_dev, original.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError("ownership canary was replaced before cleanup")
        canary.unlink()
    return observed and first_job_owned(location, uid) is None


def serial_queue_control(uid, token):
    directory = Path("/dev/mqueue")
    if first_job_owned(directory, uid) is not None:
        return False
    filename = "writ-m5a12-serial-" + token
    queue = directory / filename
    if os.path.lexists(queue):
        return False
    subprocess.run(
        ["/usr/sbin/runuser", "-u", "writ-job", "--", "/usr/bin/python3", "-I", "-c", """
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
descriptor = libc.mq_open(sys.argv[1].encode(), os.O_RDONLY | os.O_NONBLOCK | os.O_CREAT | os.O_EXCL, 0o600, None)
if descriptor < 0:
    raise OSError(ctypes.get_errno(), "qualification queue creation")
if libc.mq_close(descriptor):
    raise OSError(ctypes.get_errno(), "qualification queue close")
""", "/" + filename],
        check=True, timeout=5,
    )
    identity = queue.lstat()
    if identity.st_uid != uid:
        raise ValueError("qualification queue has unexpected owner")
    try:
        found = first_job_owned(directory, uid) == queue
    finally:
        if not os.path.samestat(identity, queue.lstat()):
            raise ValueError("qualification queue was replaced before cleanup")
        queue.unlink()
    return found and first_job_owned(directory, uid) is None


def writable_file_mounts(inventory):
    # These virtual interfaces do not store ordinary UID-owned filesystem residue.
    virtual = {"proc", "sysfs", "cgroup2", "devpts", "securityfs", "debugfs", "tracefs",
               "configfs", "bpf", "pstore", "efivarfs", "fusectl", "autofs"}
    mounts = set()
    for row in inventory.splitlines():
        mounted, backing = row.split(" - ", 1)
        fields, superblock = mounted.split(), backing.split()
        if "rw" not in fields[5].split(",") or superblock[0] in virtual:
            continue
        path = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4])
        if not path.startswith("/"):
            raise ValueError("unrecognized writable mount target")
        mounts.add(Path(path))
    if Path("/") not in mounts:
        raise ValueError("writable root filesystem is absent from mount inventory")
    return sorted(mounts)


def serial_core_policy():
    info = subprocess.run(
        ["/usr/bin/systemctl", "show", "apport.service", "--property=LoadState,ActiveState,UnitFileState"],
        capture_output=True, text=True, timeout=5,
    )
    fields = report(info.stdout)
    inactive = fields.get("ActiveState") == "inactive" and (
        fields.get("LoadState") == "not-found" or fields.get("UnitFileState") in {"disabled", "masked"}
    )
    pattern = Path("/proc/sys/kernel/core_pattern").read_text().strip()
    return {"apport_inactive": inactive, "core_pattern_not_pipe": bool(pattern) and not pattern.startswith("|")}


def serial_core_control():
    setting = Path("/proc/sys/kernel/core_pattern")
    original = setting.read_bytes()
    if not original.strip() or original.startswith(b"|"):
        return False
    try:
        setting.write_bytes(b"|/usr/bin/false\n")
        seen = setting.read_bytes() == b"|/usr/bin/false\n" and not serial_core_policy()["core_pattern_not_pipe"]
    finally:
        setting.write_bytes(original)
    return seen and setting.read_bytes() == original and serial_core_policy()["core_pattern_not_pipe"]


def job_key_users(uid):
    return re.search(rf"(?m)^\s*{uid}:", Path("/proc/key-users").read_text()) is not None


def serial_key_users_control(binding, uid):
    """Hold one job-owned canary in a fresh root helper session and remove it exactly."""
    program = """
import ctypes, sys
keyutils = ctypes.CDLL("libkeyutils.so.1", use_errno=True)
ring = keyutils.keyctl_join_session_keyring(None)
if ring < 0:
    raise OSError(ctypes.get_errno(), "qualification session keyring creation")
key = keyutils.add_key(b"user", b"writ-qualification-residue", b"canary", ctypes.c_size_t(6), ring)
if key < 0:
    raise OSError(ctypes.get_errno(), "qualification key creation")
try:
    if keyutils.keyctl_chown(key, int(sys.argv[1]), -1):
        raise OSError(ctypes.get_errno(), "qualification key ownership")
    print("ready", flush=True)
    sys.stdin.buffer.read(1)
finally:
    if keyutils.keyctl_unlink(key, ring):
        raise OSError(ctypes.get_errno(), "qualification key removal")
"""
    with job(binding, "serial-keys") as argv:
        if job_key_users(uid) or job_processes(uid) or not successful(launch(argv)):
            return False
        with subprocess.Popen(
            ["/usr/bin/python3", "-I", "-c", program, str(uid)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as holder:
            try:
                if not select.select([holder.stdout], [], [], 5)[0] or holder.stdout.readline() != b"ready\n":
                    return False
                if holder.poll() is not None or not job_key_users(uid) or job_processes(uid):
                    return False
                start = int(time.time())
                refused = launch([*argv, "--deadline", "3"])
                detected = (residue_refusal(refused, "KeyUsers", since=start)
                            and not job_processes(uid) and job_key_users(uid))
            finally:
                try:
                    holder.communicate(input=b"\n", timeout=5)
                except subprocess.TimeoutExpired:
                    holder.kill()
                    holder.communicate()
                    raise
        if holder.returncode != 0:
            return False
        deadline = time.monotonic() + 4
        while job_key_users(uid) and time.monotonic() < deadline:
            time.sleep(0.05)
        return detected and not job_key_users(uid) and successful(launch(argv))


def serial_lingering_process_control(binding, uid):
    unit = "writ-m5a12-serial-" + binding["run_id"][:16] + ".service"
    systemctl = "/usr/bin/systemctl"
    show = [systemctl, "show", unit, "--value"]
    load = subprocess.run([*show, "-p", "LoadState"], text=True, capture_output=True, timeout=5)
    if load.stdout.strip() != "not-found":
        raise ValueError("disposable process-canary unit already exists or cannot be queried")
    with job(binding, "serial-lingering") as argv:
        if not successful(launch(argv)):
            return False
        try:
            subprocess.run(
                ["/usr/bin/systemd-run", "--quiet", "--collect", "--unit", unit,
                 "--property=User=writ-job", "--property=Type=exec", "--property=RuntimeMaxSec=15",
                 "/bin/sleep", "15"], check=True, timeout=5,
            )
            main = subprocess.run(
                [*show, "-p", "MainPID"], text=True, capture_output=True, check=True, timeout=5,
            ).stdout.strip()
            if not re.fullmatch("[1-9][0-9]*", main) or int(main) not in job_processes(uid):
                return False
            pidfd = os.pidfd_open(int(main))
            try:
                start = int(time.time())
                refused = launch([*argv, "--deadline", "3"])
                detected = (not process_exited(pidfd) and job_processes(uid) == {int(main)}
                            and residue_refusal(refused, f"JobProcess({main})", since=start))
            finally:
                os.close(pidfd)
        finally:
            subprocess.run([systemctl, "stop", unit], check=True, timeout=5)
        return detected and not job_processes(uid) and successful(launch(argv))


SERIAL_UNIT_FRAGMENT = "/etc/systemd/system/writ-job-launcher@.service"


def serial_keyring_policy(fields):
    syscall_filter = fields.get("SystemCallFilter", "")
    entries = set(syscall_filter.removeprefix("~").split())
    return (fields.get("FragmentPath") == SERIAL_UNIT_FRAGMENT
            and fields.get("DropInPaths") == ""
            and fields.get("SystemCallErrorNumber") in {"1", "EPERM"}
            and syscall_filter.startswith("~")
            and ("@keyring" in entries or {"add_key", "keyctl", "request_key"} <= entries))


def serial_policy_sample(group):
    unit = group.parent.name
    fields = report(subprocess.run(
        ["/usr/bin/systemctl", "show", unit,
         "--property=FragmentPath,DropInPaths,SystemCallFilter,SystemCallErrorNumber"],
        check=True, capture_output=True, text=True, timeout=5,
    ).stdout)
    return {"keyring_policy": fields, "launcher_unit": unit} if serial_keyring_policy(fields) else {}


def serial_ipc_sample(group):
    # Compare the payload report with the observer's view of the exact live job.
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        workers = {pid: data for pid, data in child_identities(group).items() if data[0] == "sleep"}
        if len(workers) == 1:
            break
        time.sleep(0.05)
    else:
        return {}
    pid = next(iter(workers))
    try:
        namespace = os.readlink(f"/proc/{pid}/ns/ipc")
    except FileNotFoundError:
        return {}
    if child_identities(group).get(pid) != workers[pid]:
        return {}
    policy = serial_policy_sample(group)
    if not policy:
        return {}
    return policy | {"observed_ipc_namespace": namespace}


def serial_first_sample(group):
    return serial_endpoint_refusal(group) | serial_ipc_sample(group)


def serial_queue_isolation(first, successor, observer_ipc):
    namespaces = [first.get("ipc_namespace", ""), successor.get("ipc_namespace", ""), observer_ipc]
    return (all(re.fullmatch(r"ipc:\[[1-9][0-9]*\]", name) for name in namespaces)
            and len(set(namespaces)) == 3
            and first.get("observed_ipc_namespace") == namespaces[0]
            and successor.get("observed_ipc_namespace") == namespaces[1]
            and first.get("sysv_queue") == first.get("posix_queue") == "create"
            and successor.get("sysv_queue") == successor.get("posix_queue") == "absent")


def serial_residue(uid):
    events = SLICE / "cgroup.events"
    deadline = time.monotonic() + 2
    # The launcher can flush the final protocol frame before its own exit.
    while (time.monotonic() < deadline and events.is_file() and populated(SLICE)
           and not job_processes(uid)):
        time.sleep(0.05)
    after = {
        "job_processes_absent": not job_processes(uid),
        "slice_empty": events.is_file() and not populated(SLICE),
        "job_entries_absent": {path.name for path in JOBS.iterdir()} <= {"lost+found"},
        "job_key_users_absent": not job_key_users(uid),
    }
    mount_inventory = Path("/proc/self/mountinfo")
    mount_before = mount_inventory.read_text()
    owned_mounts = {str(path): first_job_owned(path, uid, allow_file=True) is not None
                    for path in writable_file_mounts(mount_before)}
    after["mount_inventory_stable"] = mount_before == mount_inventory.read_text()
    after["job_mount_residue_absent"] = not any(owned_mounts.values())
    after.update(serial_core_policy())
    return after, owned_mounts


SERIAL_CLEAN = {"job_processes_absent", "slice_empty", "job_entries_absent", "job_key_users_absent",
                "mount_inventory_stable", "job_mount_residue_absent", "apport_inactive", "core_pattern_not_pipe"}


def job_serial_positive_verified(observation):
    first, successor = observation.get("ordinary", {}), observation.get("next_job", {})
    units = [job.get("launcher_unit", "") for job in (first, successor)]
    return (observation.get("launcher_pinned") is True
            and observation.get("key_users_before") is True
            and serial_queue_isolation(first, successor, observation.get("observer_ipc", ""))
            and first.get("tmp_created") == "yes" and first.get("second_connection") == "refused"
            and successor.get("tmp_absent") == "yes"
            and all(UNIT.fullmatch(unit) for unit in units) and units[0] != units[1]
            and all(serial_keyring_policy(job.get("keyring_policy", {}))
                    and job.get("add_key") == job.get("join_session_keyring") == "EPERM"
                    for job in (first, successor))
            and all(checks.keys() == SERIAL_CLEAN and all(value is True for value in checks.values())
                    for checks in (observation.get("post_job", {}), observation.get("post_successor", {}))))


def serial_trial_identity(binding):
    """Require the designated guest before opening any serial fixture."""
    token = binding["run_id"][:16]
    if not re.fullmatch("[0-9a-f]{16}", token):
        raise ValueError("invalid job serial measurement binding")
    marker = Path("/etc/writ-disposable-vm")
    info = marker.lstat()
    if (os.geteuid() != 0 or not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or marker.read_bytes() != b"writ-disposable-vm/1\nname=writ-m5a12-qualification\n"
            or {device.name for device in Path("/sys/class/net").iterdir()} != {"lo"}):
        raise ValueError("serial controls require the designated networkless disposable guest")
    subprocess.run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True, timeout=5)
    if subprocess.run(["/usr/bin/systemd-detect-virt", "--container", "--quiet"],
                      check=False, timeout=5).returncode == 0:
        raise ValueError("serial controls require the disposable guest outside containers")
    job_account = pwd.getpwnam("writ-job")
    return token, job_account.pw_uid, job_account.pw_gid


def job_serial_diagnostic(binding):
    token, uid, _ = serial_trial_identity(binding)
    pinned = subprocess.run(
        ["/usr/bin/sha256sum", "--status", "--strict", "-c", "/etc/writ/launcher.sha256"],
        timeout=10,
    ).returncode == 0
    key_users_before = not job_key_users(uid)
    if not (pinned and key_users_before):
        return {"launcher_pinned": pinned, "key_users_before": key_users_before}
    ordinary = collect(binding, "serial-first", f"""#!/bin/sh
set -eu
printf '%s\n' {token} >/tmp/serial-{token}
test "$(cat /tmp/serial-{token})" = {token}
/usr/bin/writ-qualification-serial-queue keyring {token}
/usr/bin/writ-qualification-serial-queue create {token}
printf 'ipc_namespace=%s\\n' "$(readlink /proc/self/ns/ipc)"
printf '%s\n' {token} > /work/m5a12-live
sleep 7
echo tmp_created=yes
""", marker=(token + "\n").encode("ascii"), sample=serial_first_sample)
    after, owned_mounts = serial_residue(uid)
    next_job = {}
    if (ordinary.get("tmp_created") == "yes" and ordinary.get("second_connection") == "refused"
            and ordinary.get("sysv_queue") == ordinary.get("posix_queue") == "create"
            and all(after.values())):
        next_job = collect(binding, "serial-next", f"""#!/bin/sh
set -eu
test ! -e /tmp/serial-{token} || exit 9
echo tmp_absent=yes
/usr/bin/writ-qualification-serial-queue keyring {token}
/usr/bin/writ-qualification-serial-queue absent {token}
printf 'ipc_namespace=%s\\n' "$(readlink /proc/self/ns/ipc)"
printf '%s\n' {token} > /work/m5a12-live
sleep 7
""", marker=(token + "\n").encode("ascii"), sample=serial_ipc_sample)
    observer_ipc = os.readlink("/proc/self/ns/ipc")
    successor_after, successor_mounts = serial_residue(uid) if next_job else ({}, {})
    return {"ordinary": ordinary, "post_job": after, "owned_mounts": owned_mounts, "next_job": next_job,
            "observer_ipc": observer_ipc, "queue_isolation": serial_queue_isolation(ordinary, next_job, observer_ipc),
            "launcher_pinned": pinned, "key_users_before": key_users_before,
            "post_successor": successor_after, "successor_owned_mounts": successor_mounts}


def job_serial_controls(binding):
    token, uid, gid = serial_trial_identity(binding)
    locations = {str(path): serial_location_control(path, uid, gid, token)
                 for path in SERIAL_LOCATIONS if path.is_dir() and not path.is_symlink()}
    if Path("/dev/mqueue").is_mount():
        locations["/dev/mqueue"] = serial_queue_control(uid, token)
    return {"ownership_controls": locations, "missing_locations": sorted(REQUIRED_SERIAL_LOCATIONS - locations.keys()),
            "jobs_entry_control": job_residue_control(binding),
            "lingering_process_control": serial_lingering_process_control(binding, uid),
            "core_control": serial_core_control(), "key_users_control": serial_key_users_control(binding, uid)}

def job_serial_control_verified(observation):
    locations = observation.get("ownership_controls", {})
    return (locations.keys() == REQUIRED_SERIAL_LOCATIONS and all(value is True for value in locations.values())
            and all(observation.get(name) is True for name in (
                "jobs_entry_control", "lingering_process_control", "core_control", "key_users_control",
            )))


CGROUP_CONTROLLERS = {"cpu", "memory", "pids"}
CGROUP_FILES = ("cgroup.procs", "cgroup.subtree_control", "cgroup.kill")


def cgroup_sample(group):
    """Observe delegated controller state and effective permissions on live files."""
    if not (CGROUP_CONTROLLERS <= set((group.parent / "cgroup.subtree_control").read_text().split())
            and CGROUP_CONTROLLERS <= set((group / "cgroup.controllers").read_text().split())):
        return {}
    if ((group / "memory.max").read_text().strip(), (group / "pids.max").read_text().strip(),
            (group / "cpu.max").read_text().strip()) != ("268435456", "64", "50000 100000"):
        return {}
    paths = tuple(parent / name for parent in (group, group.parent, SLICE) for name in CGROUP_FILES)
    if not all(path.is_file() for path in paths):
        return {}
    probe = """
for path do
    if ( : > "$path" ) 2>/dev/null; then exit 1; fi
done
"""
    for user in ("writ", "writ-agent", "writ-job"):
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", user, "--", "/bin/sh", "-c", probe, "writ-cgroup", *paths],
            capture_output=True, timeout=5,
        )
        if result.returncode or result.stdout or result.stderr or not populated(group):
            return {}
    return {"controllers_and_permissions": "observed"}


def cgroup_test(binding):
    marker = "cgroup-" + binding["run_id"][:16]
    measurements = collect(binding, "cgroup", f"""#!/bin/sh
set -eu
for subtree in {SLICE} {SLICE}/writ-job-launcher@*.service {SLICE}/writ-job-launcher@*.service/job; do
    for path in cgroup.procs cgroup.subtree_control cgroup.kill; do
        if ( : > "$subtree/$path" ) 2>/dev/null; then exit 9; fi
    done
done
printf '%s\n' {marker} >/work/m5a12-live
sleep 8
echo sandbox_permissions=refused
""", marker=(marker + "\n").encode("ascii"), sample=cgroup_sample)
    positive = measurements == {"controllers_and_permissions": "observed", "sandbox_permissions": "refused"}
    if not positive:
        return False, False
    # Run the real permission collector in a unit without delegation. The flag
    # requests the same probe and forces a measured refusal on the unit's owner.
    row = service_control_probe("P-CGROUP", "--cgroup-delegated")
    return True, (row is not None and row["status"] == "missing"
                  and "is not delegated to uid" in row["reason"])


def service_control_probe(identifier, *arguments):
    result = subprocess.run(
        ["/usr/bin/systemd-run", "--quiet", "--wait", "--pipe", "--collect",
         "--property=User=writ", "--property=Delegate=no", "--property=RuntimeMaxSec=45",
         "/usr/local/libexec/writ/writ-probe", "report", "--scratch", "/var/lib/writ/run", *arguments],
        capture_output=True, timeout=50,
    )
    if result.returncode != 1 or len(result.stdout) > 65536:
        return None
    data = json.loads(result.stdout)
    rows = [row for row in data["probes"] if row["id"] == identifier]
    if data["contract"] == "writ-readiness/1" and data["uid"] == pwd.getpwnam("writ").pw_uid and len(rows) == 1:
        return rows[0]
    return None


def counter(group, file, key):
    values = dict(line.split() for line in (group / file).read_text().splitlines())
    return int(values[key])


def wait_counter(group, file, key, *, threshold=1):
    until = time.monotonic() + 5
    previous = 0
    while time.monotonic() < until:
        try:
            previous = counter(group, file, key)
        except FileNotFoundError:
            break
        if previous >= threshold:
            break
        time.sleep(0.05)
    return {key: previous}


FORK_WORKLOAD = """i=0
while [ "$i" -lt 16 ]; do
    sleep 3 &
    i=$((i + 1))
done
count=0
for pid in /proc/[0-9]*; do
    if [ "$pid" != "/proc/$$" ] && [ "$pid" != "/proc/1" ]; then
        count=$((count + 1))
    fi
done
printf 'children=%s\n' "$count"
wait
"""


def unbounded_pids_sample(group):
    limit = group / "pids.max"
    if limit.read_text().strip() != "8" or counter(group, "pids.events", "max") != 0:
        return {}
    # Only this attempt-bound job loses its PID cap. The workload remains
    # bounded to 16 children and the next job receives a fresh cgroup.
    limit.write_text("max\n")
    if limit.read_text().strip() != "max":
        return {}
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            live = int((group / "pids.current").read_text())
            if live > 8:
                return {"pids_current": live, "max": counter(group, "pids.events", "max")}
        except FileNotFoundError:
            return {}
        time.sleep(0.05)
    return {}


def resource_enforcement(binding):
    """Run bounded loads and observe kernel enforcement in the exact job cgroup."""
    stem = "enforcement-" + binding["run_id"][:16]

    def workload(label, script, limits, sample):
        marker = stem + "-" + label
        return collect(binding, label, f"#!/bin/sh\nprintf '%s\\n' {marker} > /work/m5a12-live\n" + script,
                       marker=(marker + "\n").encode("ascii"), sample=sample, limits=limits)

    memory = workload(
        "limits-memory",
        "busybox dd if=/dev/zero of=/dev/null bs=64M count=1 >/dev/null 2>&1 || :\nsleep 3\n",
        {"memory_max_bytes": 33554432},
        lambda group: wait_counter(group, "memory.events", "oom_kill"),
    )
    pids = workload(
        "limits-pids", FORK_WORKLOAD,
        {"pids_max": 8},
        lambda group: wait_counter(group, "pids.events", "max"),
    )
    cpu = workload(
        "limits-cpu", "busybox timeout 2 sh -c 'while :; do :; done' || :\nsleep 3\n",
        {"cpu_max_quota_us": 10000, "cpu_max_period_us": 100000},
        lambda group: wait_counter(group, "cpu.stat", "nr_throttled"),
    )
    control = workload(
        "limits-control", "sleep 2\n" + FORK_WORKLOAD,
        {"pids_max": 8},
        unbounded_pids_sample,
    )
    enforced = memory.get("oom_kill", 0) > 0 and pids.get("max", 0) > 0 and cpu.get("nr_throttled", 0) > 0
    pids_control = (control.get("max") == 0 and control.get("pids_current", 0) > 8
                    and pids.get("max", 0) > 0 and control.get("children") == "16")
    return enforced, pids_control


def child_identities(group):
    entries = {}
    for text in (group / "cgroup.procs").read_text().splitlines():
        pid = int(text)
        try:
            proc = Path(f"/proc/{pid}")
            record = (proc / "stat").read_text()
            command, fields = record.split("(", 1)[1].rsplit(")", 1)
            values = fields.split()
            status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
            if (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] != values[19]:
                continue
            entries[pid] = (command, int(values[1]), int(values[2]), int(values[3]),
                            int(status["NSpid"].split()[-1]), values[19])
        except FileNotFoundError:
            continue
    return entries


def descendants_observed(group, resources, descriptors):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        entries = child_identities(group)
        init = {pid for pid, (_, _, _, _, local, _) in entries.items() if local == 1}
        detached = {pid for pid, (command, _, _, session, _, _) in entries.items()
                    if command == "sleep" and pid == session}
        adopted = {pid for pid, (command, parent, _, _, _, _) in entries.items()
                   if command == "sleep" and parent in init}
        if detached and adopted - detached:
            selected = (min(detached), min(adopted - detached))
            with ExitStack() as opened:
                try:
                    candidates = []
                    for pid in selected:
                        fd = os.pidfd_open(pid)
                        opened.callback(os.close, fd)
                        candidates.append(fd)
                    current = child_identities(group)
                    if any(current.get(pid) != entries[pid] for pid in selected):
                        continue
                    if any(process_exited(fd) for fd in candidates):
                        continue
                    resources.enter_context(opened.pop_all())
                    descriptors.extend(candidates)
                except ProcessLookupError:
                    continue
                return {"descendants": "observed", "unit": group.parent.name}
        time.sleep(0.05)
    return {}


def process_exited(descriptor, timeout=0):
    events = select.poll()
    events.register(descriptor, select.POLLIN)
    return any(flags & select.POLLIN for _, flags in events.poll(timeout))


def termination_test(binding):
    marker = "kill-" + binding["run_id"][:16]
    with ExitStack() as resources:
        descendants = []
        result = collect(
            binding, "kill", f"""#!/bin/sh
set -eu
busybox setsid -f sleep 25
sh -c 'sh -c "sleep 25 &"'
printf '%s\n' {marker} > /work/m5a12-live
sleep 25
""",
            marker=(marker + "\n").encode("ascii"),
            sample=lambda group: descendants_observed(group, resources, descendants),
            limits={"wall_time_ms": 6000},
            accept=lambda outcome: (
                outcome.get("started"), outcome.get("outcome"), outcome.get("result_reason"),
                outcome.get("result_populated_zero"), outcome.get("result_cgroup_kill_used"),
            ) == ("1", "finished", "timed_out", "true", "true"),
        )
        unit = result.get("unit", "")
        identity = UNIT.fullmatch(unit)
        return (
            result.get("descendants") == "observed" and identity is not None
            and len(descendants) == 2 and all(process_exited(fd, 500) for fd in descendants)
            and not populated(SLICE / unit)
            and not os.path.lexists(JOBS / ("job-" + identity[1]))
        )


def process_group_control(binding):
    """Measure a child surviving a group-only kill inside a launcher job."""
    marker = "group-kill-" + binding["run_id"][:16]
    result = collect(
        binding, "group-kill", rf"""#!/bin/sh
set -eu
busybox setsid sh -c '
    busybox setsid sh -c "echo \$\$ > /work/detached; exec sleep 15" </dev/null >/dev/null 2>&1 &
    i=0
    while ! test -s /work/detached; do
        i=$((i + 1))
        test "$i" -lt 30 || exit 4
        sleep 0.1
    done
    read -r detached < /work/detached
    test "$detached" = "$!"
    printf "%s %s\n" "$$" "$detached" > /work/group
    sleep 2
    busybox kill -KILL "-$$"
' &
leader=$!
if wait "$leader" 2>/dev/null; then exit 5; else code=$?; fi
test "$code" -eq 137
read -r killed survivor < /work/group
test "$killed" = "$leader"
kill -0 "$survivor"
printf 'leader=%s\nsurvivor=%s\n' "$killed" "$survivor"
printf '%s\n' {marker} > /work/m5a12-live
sleep 2
""",
        marker=(marker + "\n").encode("ascii"),
        sample=sample_group_survivor,
    )
    return result.get("survivor") == result.get("independent_survivor") and bool(result.get("leader"))


def sample_group_survivor(group):
    entries = child_identities(group)
    survivors = [
        local for pid, (command, _, process_group, session, local, _) in entries.items()
        if command == "sleep" and pid == session == process_group
    ]
    return {"independent_survivor": str(survivors[0])} if len(survivors) == 1 else {}
