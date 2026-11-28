"""Scoped disposable fault-guest experiment for the launcher-view /tmp control."""

import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import stat
import subprocess
import tempfile
import time

from job_denial import remove_exact_canary, snapshot_paths
from launcher_checks import SLICE, populated, report
from launcher_measure import job_processes, process_exited, protected_executable
from reference_observe import confirm_guest

TEMPLATE = Path("/etc/systemd/system/writ-job-launcher@.service")
FAULT_UNIT = Path("/etc/systemd/system/writ-ci-fault-qualification.service")
SYSTEMCTL = "/usr/bin/systemctl"
SH = Path("/usr/bin/dash")
SANDBOX_PROPERTIES = frozenset({
    "NoNewPrivileges", "CapabilityBoundingSet", "AmbientCapabilities", "UMask",
    "LimitCORE", "LimitSIGPENDING", "LimitNOFILE", "ProtectSystem", "TemporaryFileSystem",
    "BindReadOnlyPaths", "BindPaths", "ProtectHome", "PrivateTmp", "InaccessiblePaths",
    "PrivateDevices", "PrivateIPC", "PrivateNetwork", "KeyringMode", "SystemCallFilter",
    "SystemCallErrorNumber", "ProtectKernelTunables", "ProtectKernelModules", "ProtectKernelLogs",
    "ProtectClock", "ProtectHostname", "LockPersonality", "RestrictRealtime", "RestrictSUIDSGID",
    "SystemCallArchitectures",
})
REQUIRED = {
    "PrivateTmp": "yes", "PrivateIPC": "yes", "PrivateNetwork": "yes",
    "ProtectHome": "yes", "ProtectSystem": "strict", "NoNewPrivileges": "yes",
    "SystemCallErrorNumber": "EPERM",
}


def control_properties(raw):
    """Copy all reviewed sandbox directives, retaining list order and multiplicity."""
    values = {}
    properties = []
    in_service = False
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            in_service = line == "[Service]"
            continue
        if line.endswith("\\"):
            raise ValueError("launcher unit has an unreviewed continuation")
        key, separator, value = line.partition("=")
        if not separator:
            raise ValueError("invalid launcher unit directive")
        if in_service and key in SANDBOX_PROPERTIES:
            values[key] = value
            properties.append(line)
    if set(values) != SANDBOX_PROPERTIES or any(values.get(key) != value for key, value in REQUIRED.items()):
        raise ValueError("launcher view settings differ from the reviewed template")
    if any(len([prop for prop in properties if prop.startswith(key + "=")]) != 1 for key in REQUIRED):
        raise ValueError("duplicate required launcher view setting")
    return properties


def protected_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_nlink != 1:
        raise ValueError(f"unprotected qualification input {path}")
    return path.read_bytes()


def unit_properties(unit, fields):
    return report(subprocess.run(
        [SYSTEMCTL, "show", "--all", unit, "--property=" + ",".join(fields)],
        check=True, capture_output=True, text=True, timeout=5,
    ).stdout)


def observe_trial(unit, child, account, command):
    fields = ("MainPID", "InvocationID", "ControlGroup")
    deadline = time.monotonic() + 3
    while child.poll() is None and time.monotonic() < deadline:
        try:
            properties = unit_properties(unit, fields)
        except subprocess.CalledProcessError:
            time.sleep(0.05)
            continue
        match = re.fullmatch(r"[1-9][0-9]*", properties.get("MainPID", ""))
        invocation = properties.get("InvocationID", "")
        group = "/writ.slice/writ-jobs.slice/" + unit
        if (match is None or not re.fullmatch(r"[a-f0-9]{32}", invocation)
                or properties.get("ControlGroup") != group):
            time.sleep(0.05)
            continue
        pid = int(match[0])
        proc = Path("/proc") / str(pid)
        try:
            handle = os.pidfd_open(pid)
        except ProcessLookupError:
            continue
        try:
            status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
            links = {name: (proc / "ns" / name).readlink().as_posix()
                     for name in ("pid", "mnt", "user", "ipc", "net")}
            host = {name: (Path("/proc/self/ns") / name).readlink().as_posix() for name in links}
            if (not (proc / "exe").samefile(SH) or (proc / "cmdline").read_bytes() != command
                    or status["Uid"].split() != [str(account.pw_uid)] * 4
                    or status["Gid"].split() != [str(account.pw_gid)] * 4
                    or set(status["Groups"].split()) - {str(account.pw_gid)}
                    or any(int(status[key].strip(), 16) for key in ("CapEff", "CapPrm", "CapAmb"))
                    or status["NoNewPrivs"].strip() != "1" or status["Seccomp"].strip() != "2"
                    or (proc / "attr/current").read_text().strip() != "writ-job-child (enforce)"
                    or (proc / "cgroup").read_text() != f"0::{group}\n"
                    or any((links[name] == host[name]) != (name in ("pid", "user")) for name in links)
                    or process_exited(handle) or unit_properties(unit, fields) != properties):
                return {}
            return {"pid": pid, "invocation": invocation, "cgroup": group, "namespaces": links}
        except FileNotFoundError:
            continue
        finally:
            os.close(handle)
    return {}


def run_trial(token, directory, properties, account, control):
    label = "bound" if control else "baseline"
    unit = f"writ-m5a12-denial-{label}-{token}.service"
    target = directory / "canary"
    program = ("set -C; umask 077; "
               f"if (printf '%s\\n' {token} >{shlex.quote(str(target))}) 2>/dev/null; "
               "then echo write=allowed; else echo write=denied; fi; "
               "/usr/bin/sleep 5; exit 0")
    command = [str(SH), "-c", program]
    argv = ["/usr/bin/systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--service-type=exec",
            f"--unit={unit}", f"--uid={account.pw_uid}", f"--gid={account.pw_gid}", "--slice=writ-jobs.slice",
            "--property=AppArmorProfile=writ-job-child", "--property=KillMode=control-group",
            "--property=RuntimeMaxSec=8s", *(f"--property={line}" for line in properties)]
    if control:
        argv.append(f"--property=BindPaths={directory}")
    payload = (token + "\n").encode("ascii")
    inventory = snapshot_paths((str(directory),))[str(directory)]
    if target.exists() or populated(SLICE) or job_processes(account.pw_uid):
        raise ValueError("comparison must start with empty job state")
    try:
        with subprocess.Popen([*argv, "--", *command], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                observation = observe_trial(unit, child, account, b"\0".join(map(os.fsencode, command)) + b"\0")
                output, _stderr = child.communicate(timeout=12)
            finally:
                if child.poll() is None:
                    subprocess.run([SYSTEMCTL, "stop", unit], timeout=5, check=False)
                    child.kill()
            observed = os.path.lexists(target)
            if (child.returncode != 0 or not observation or populated(SLICE) or job_processes(account.pw_uid)
                    or observed != control or output != ("write=allowed\n" if control else "write=denied\n")):
                return {}
            return observation | {"unit": unit, "mode": label, "host_canary": observed}
    finally:
        if os.path.lexists(target):
            remove_exact_canary(target, payload, inventory)


def main():
    confirm_guest()
    protected_file(FAULT_UNIT)
    instance = "writ-job-launcher@qualification-denial-test.service"
    effective = unit_properties(instance, ("FragmentPath", "DropInPaths"))
    if effective != {"FragmentPath": str(TEMPLATE), "DropInPaths": ""} or not protected_executable(SH):
        raise ValueError("comparison requires the unmodified ordinary unit and host shell")
    raw = protected_file(TEMPLATE)
    properties = control_properties(raw.decode("ascii"))
    account = pwd.getpwnam("writ-job")
    token = secrets.token_hex(12)
    with tempfile.TemporaryDirectory(prefix="writ-m5a12-denial-", dir="/tmp") as name:
        directory = Path(name)
        os.chown(directory, 0, account.pw_gid)
        directory.chmod(0o770)
        baseline = run_trial(token, directory, properties, account, False)
        control = run_trial(token, directory, properties, account, True) if baseline else {}
    if (not baseline or not control or baseline["invocation"] == control["invocation"]
            or protected_file(TEMPLATE) != raw
            or unit_properties(instance, ("FragmentPath", "DropInPaths")) != effective):
        raise SystemExit("The comparison did not provide complete /tmp evidence")
    print(json.dumps({"launcher_unit_sha256": hashlib.sha256(raw).hexdigest(),
                      "baseline": baseline, "control": control}, sort_keys=True))


if __name__ == "__main__":
    main()
