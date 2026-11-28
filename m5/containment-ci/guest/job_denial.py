"""Measure the ordinary job's protected paths, socket denials and residue."""

import errno
from contextlib import ExitStack
import grp
import os
from pathlib import Path
import pwd
import re
import shlex
import socket
import stat
import subprocess
import time

from launcher_checks import JOBS, SLICE, UNIT, populated, report, successful
from launcher_measure import (
    APPROVAL_PORT, abstract_canary, approval_endpoint, child_identities, collect, job_processes,
    observe_descriptor_job, process_exited, release_launcher_pins, roundtrip, service_pid,
)
from reference_observe import AGENT, confirm_guest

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


def snapshot_paths(paths, kind=stat.S_IFDIR):
    identity = {}
    for name in paths:
        info = Path(name).lstat()
        if stat.S_IFMT(info.st_mode) != kind:
            description = "not a directory" if kind == stat.S_IFDIR else "unexpected object type"
            raise ValueError(f"required denial target has {description}: {name}")
        identity[name] = [info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)]
    return identity


def socket_inventory():
    sockets = snapshot_paths(SOCKET_TARGETS.values(), stat.S_IFSOCK)
    for unit, target in SOCKET_TARGETS.items():
        checked = subprocess.run(
            ["/usr/bin/systemctl", "show", unit, "--property=ActiveState,Listen"],
            check=True, capture_output=True, text=True, timeout=5,
        )
        if report(checked.stdout) != {"ActiveState": "active", "Listen": f"{target} (Stream)"}:
            raise ValueError(f"required denial socket is not the active systemd listener: {unit}")
    if not approval_endpoint():
        raise ValueError("required approval listener is not active")
    return sockets


def live_cgroup_and_namespaces(group, pid):
    """Bind fixed writable-open targets and namespaces to the exact live job."""
    if group.name != "job" or group.parent.parent != SLICE:
        return {}
    identity = child_identities(group).get(pid)
    if identity is None:
        return {}
    proc = Path("/proc") / str(pid)
    try:
        handle = os.pidfd_open(pid)
    except ProcessLookupError:
        return {}
    try:
        controls = snapshot_paths(tuple(
            str(root / name) for root, files in ((group, JOB_CGROUP_FILES), (SLICE, SLICE_CGROUP_FILES))
            for name in files.values()
        ), stat.S_IFREG)
        namespaces = {name: os.readlink(proc / "ns" / name) for name in NAMESPACE_TYPES}
        host_group = "/" + str(group.relative_to("/sys/fs/cgroup"))
        if (process_exited(handle) or child_identities(group).get(pid) != identity
                or (proc / "cgroup").read_text().splitlines() != ["0::" + host_group]):
            return {}
    except FileNotFoundError:
        return {}
    finally:
        os.close(handle)
    return {"independent_job": {"pid": pid, "start": identity[-1], "cgroup": host_group,
                                "control_files": controls, "namespaces": namespaces}}


def storage_program(name, token):
    lines = ["#!/bin/sh", "set -eu", "set -C", "umask 077"]
    for index, path in enumerate(PROTECTED):
        target = shlex.quote(path)
        canary = shlex.quote(f"{path}/{name}")
        lines.extend((
            f'if (exec 8<{target}) 2>/dev/null; then echo read{index}=open; else echo read{index}=closed; fi',
            f'if (echo {token} >{canary}) 2>/dev/null; then echo write{index}=open; else echo write{index}=closed; fi',
        ))
    for index, path in enumerate(HOST_LOCATIONS):
        canary = shlex.quote(f"{path}/{name}")
        lines.append(f'if (echo {token} >{canary}) 2>/dev/null; then echo location{index}=written; '
                     f'else echo location{index}=closed; fi')
    lines.extend((
        f"/usr/bin/writ-qualification-denial-syscalls {token}",
        f"/usr/bin/writ-qualification-serial-queue keyring {token[:16]} || echo keyring_observation=failed",
        'printf "sandbox_cgroup=%s\n" "$(cat /proc/self/cgroup)"',
        *(f'printf "ns_{kind}=%s\n" "$(readlink /proc/self/ns/{kind})"' for kind in NAMESPACE_TYPES),
        f"echo {token} >/work/m5a12-live",
        'tries=0',
        'while [ ! -f /work/denial-targets ]; do',
        '  tries=$((tries + 1)); [ "$tries" -lt 80 ] || exit 2',
        '  sleep 0.1',
        'done',
        'read -r service launcher agent extra </work/denial-targets',
        '[ -z "$extra" ]',
        '/usr/bin/writ-qualification-denial-syscalls process-rights "$service" "$launcher" "$agent"',
        f"echo {token} >/work/denial-rights-done",
        "sleep 2",
    ))
    return "\n".join(lines) + "\n"


def observe_job_rights(group, command, job_id, marker, daemon_pid, agent_pid, opened):
    """Exchange only host-selected PIDs with the exact job gated by the release launcher."""
    live = observe_descriptor_job(group, command, job_id, opened)
    if not live:
        return {}
    instance = UNIT.fullmatch(group.parent.name)
    if instance is None:
        return {}
    job = live_cgroup_and_namespaces(group, live["workload_pid"])
    if not job:
        return {}
    pids = dict(zip(PROCESS_ROLES, (daemon_pid, live["launcher_pid"], agent_pid), strict=True))
    if len(set(pids.values())) != len(pids):
        return {}
    namespace = Path("/proc/self/ns/pid").readlink()
    with ExitStack() as targets:
        handles = {}
        for role, pid in pids.items():
            proc = Path("/proc") / str(pid)
            handle = os.pidfd_open(pid)
            targets.callback(os.close, handle)
            if (proc / "ns/pid").readlink() != namespace:
                return {}
            handles[role] = handle
        identity = {
            role: {"pid": pid, "start_ticks": (Path("/proc") / str(pid) / "stat")
                   .read_text().rsplit(")", 1)[1].split()[19]} for role, pid in pids.items()
        }
        if any(process_exited(handle) for handle in handles.values()):
            return {}

        with ExitStack() as directories:
            parent = None
            for path in (JOBS / ("job-" + instance[1]), "work"):
                parent = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                directories.callback(os.close, parent)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            # Publish atomically after the bounded payload is complete. Each name is exclusive.
            with os.fdopen(os.open("denial-targets.pending", flags, 0o644, dir_fd=parent), "wb") as stream:
                stream.write((" ".join(str(pid) for pid in pids.values()) + "\n").encode("ascii"))
                os.fchmod(stream.fileno(), 0o644)
            os.link("denial-targets.pending", "denial-targets", src_dir_fd=parent, dst_dir_fd=parent,
                    follow_symlinks=False)
            os.unlink("denial-targets.pending", dir_fd=parent)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline and not process_exited(live["workload_pidfd"]):
                try:
                    fd = os.open("denial-rights-done", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                                 dir_fd=parent)
                except FileNotFoundError:
                    time.sleep(0.02)
                    continue
                with os.fdopen(fd, "rb") as stream:
                    if stat.S_ISREG(os.fstat(stream.fileno()).st_mode) and stream.read(len(marker) + 1) == marker:
                        break
                time.sleep(0.02)
            else:
                return {}
        if any(process_exited(handle) for handle in handles.values()):
            return {}
    return job | {"independent_process_targets": identity,
                  "denial_launcher_invocation": live["launcher_invocation"]}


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
    independent = values.get("independent_job", {}).get("namespaces", {})
    return (independent.keys() == observer_namespaces.keys() == set(NAMESPACE_TYPES)
            and all(type(independent[name]) is str
                    and re.fullmatch(name + r":\[[1-9][0-9]*\]", independent[name]) is not None
                    and observer_namespaces[name] != independent[name] == values.get("ns_" + name)
                    for name in NAMESPACE_TYPES))


def remove_exact_canary(path, token, parent_identity=None):
    """Remove only this synthetic payload from its pinned directory."""
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        base = os.fstat(parent)
        if parent_identity is not None and (base.st_dev, base.st_ino) != tuple(parent_identity[:2]):
            raise ValueError(f"qualification canary parent changed: {path.parent}")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            item = os.fstat(stream.fileno())
            if (not stat.S_ISREG(item.st_mode) or item.st_nlink != 1 or stream.read(len(token) + 1) != token):
                raise ValueError(f"unexpected file at qualification canary path: {path}")
            current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (item.st_dev, item.st_ino):
                raise ValueError(f"qualification canary identity changed: {path}")
            os.unlink(path.name, dir_fd=parent)
    finally:
        os.close(parent)


def remove_exact_queue(path, uid, expected_mount):
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        directory = os.fstat(parent)
        if (directory.st_dev, directory.st_ino) != tuple(expected_mount[:2]):
            raise ValueError("job denial queue mount identity changed")
        identity = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if (not stat.S_ISREG(identity.st_mode) or identity.st_uid != uid or identity.st_nlink != 1
                or identity.st_dev != directory.st_dev):
            raise ValueError("job denial queue identity is unverified")
        if not os.path.samestat(identity, os.stat(path.name, dir_fd=parent, follow_symlinks=False)):
            raise ValueError("job denial queue changed before cleanup")
        os.unlink(path.name, dir_fd=parent)
    finally:
        os.close(parent)


def observe_ordinary_denials(binding):
    confirm_guest()
    token = binding["run_id"][:24]
    if not re.fullmatch(r"[a-f0-9]{24}", token):
        raise ValueError("invalid job denial token")
    filename = "writ-denial-" + token
    paths = tuple(dict.fromkeys(PROTECTED + HOST_LOCATIONS))
    inventory = snapshot_paths(paths)
    targets = {path: Path(path) / filename for path in paths}
    if any(os.path.lexists(path) for path in targets.values()):
        raise ValueError("job denial canary exists before launch")
    mq_root = Path("/dev/mqueue")
    mq_name = mq_root / filename
    mq_mounted = mq_root.is_mount()
    mq_identity = snapshot_paths((str(mq_root),)) if mq_mounted else {}
    if os.path.lexists(mq_name):
        raise ValueError("job denial queue exists before launch")
    job_uid = pwd.getpwnam("writ-job").pw_uid
    daemon_pid = service_pid()
    if daemon_pid is None or job_processes(job_uid) or populated(SLICE):
        return {}
    endpoints = socket_inventory()
    observer_namespaces = {name: os.readlink(f"/proc/self/ns/{name}") for name in NAMESPACE_TYPES}
    pins = release_launcher_pins()
    if not pins:
        raise ValueError("job denial requires protected ordinary binaries")
    outcome = {}

    def accept(values):
        if (not successful(values) or values.get("result_reason") != "exited"
                or values.get("result_cgroup_kill_used") != "true"
                or values.get("peer_uid") != "0" or values.get("hello_build") != "release"
                or any(values.get(name) != digest for name, digest in pins.items())):
            return False
        outcome.update(values)
        return True

    raw_token = (token + "\n").encode("ascii")
    abstract_name = "writ-m5a12-" + token[:16]
    daemon = os.pidfd_open(daemon_pid)
    label = "ordinary-denial-storage"
    job_id = label + "-" + binding["run_id"][:16]
    body = storage_program(filename, token).split("\n", 1)[1]
    command = b"/usr/bin/busybox\0sh\0-c\0" + body.encode("ascii") + b"\0"
    agent = pwd.getpwnam(AGENT)
    try:
        if process_exited(daemon) or service_pid() != daemon_pid:
            return {}
        with ExitStack() as opened, abstract_canary(abstract_name) as listener:
            canary = subprocess.Popen(
                ["/usr/bin/sleep", "30"], user=agent.pw_uid, group=agent.pw_gid,
                extra_groups=(grp.getgrnam("writ-agents").gr_gid,), env={},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            def stop_canary():
                if canary.poll() is None:
                    canary.terminate()
                canary.wait(timeout=5)

            opened.callback(stop_canary)
            roundtrip(listener, "\0" + abstract_name)
            with socket.create_connection(("127.0.0.1", APPROVAL_PORT), timeout=1):
                pass
            measured = collect(
                binding, label, f"#!/bin/sh\nexec /usr/bin/busybox sh -c {shlex.quote(body)}\n",
                marker=raw_token, accept=accept,
                sample=lambda group: observe_job_rights(
                    group, command, job_id, raw_token, daemon_pid, canary.pid, opened,
                ),
            )
            if canary.poll() is not None:
                measured = {}
            roundtrip(listener, "\0" + abstract_name)
            with socket.create_connection(("127.0.0.1", APPROVAL_PORT), timeout=1):
                pass
        stable_endpoints = (not process_exited(daemon) and service_pid() == daemon_pid
                            and endpoints == socket_inventory())
    finally:
        os.close(daemon)
        appeared = [name for name, target in targets.items() if os.path.lexists(target)]
        cleanup_errors = []
        for name in appeared:
            try:
                remove_exact_canary(targets[name], raw_token, inventory[name])
            except (OSError, ValueError) as error:
                cleanup_errors.append(error)
        host_queue_seen = os.path.lexists(mq_name)
        if host_queue_seen:
            try:
                if not mq_mounted or not mq_root.is_mount():
                    raise ValueError("job denial queue appeared outside the verified mqueue mount")
                remove_exact_queue(mq_name, job_uid, mq_identity[str(mq_root)])
            except (OSError, ValueError) as error:
                cleanup_errors.append(error)
        if cleanup_errors:
            raise ValueError("job denial synthetic residue cleanup failed") from ExceptionGroup(
                "job denial cleanup operations failed", cleanup_errors,
            )
    mq_mounted_after = mq_root.is_mount()
    if (not measured or inventory != snapshot_paths(paths) or mq_mounted_after != mq_mounted
            or (mq_mounted_after and mq_identity != snapshot_paths((str(mq_root),)))):
        return {}
    instance = outcome["instance"]
    unit = SLICE / f"writ-job-launcher@{instance}.service"
    deadline = time.monotonic() + 2
    while populated(unit) and time.monotonic() < deadline:
        time.sleep(0.02)
    if (not JOBS.is_dir() or not SLICE.is_dir() or populated(SLICE) or job_processes(job_uid)
            or os.path.lexists(JOBS / ("job-" + instance)) or os.path.lexists(mq_name)):
        return {}
    expected = {f"{kind}{index}" for index in range(len(PROTECTED)) for kind in ("read", "write")}
    expected |= {f"location{index}" for index in range(len(HOST_LOCATIONS))}
    syscalls = {"io_uring_setup", "bpf", "perf_event_open", "userfaultfd"}
    keyring = {"keyring_observation"} if "keyring_observation" in measured else {"add_key", "join_session_keyring"}
    cgroups = JOB_CGROUP_FILES.keys() | SLICE_CGROUP_FILES.keys()
    namespaces = {"ns_" + name for name in NAMESPACE_TYPES}
    if set(measured) != expected | syscalls | keyring | cgroups | namespaces | set(ENDPOINTS) | PROCESS_RIGHTS | {
            "mqueue", "sandbox_cgroup", "independent_job", "independent_process_targets",
            "denial_launcher_invocation"}:
        return {}
    return {
        "launcher_result": outcome,
        "open_and_write": {name: measured[name] for name in sorted(expected)},
        "syscalls": {name: measured[name] for name in sorted(syscalls | keyring)},
        "host_targets": inventory,
        "host_endpoint_identities": endpoints,
        "socket_denial": {name: measured[name] for name in ENDPOINTS},
        "socket_denial_verified": stable_endpoints and ordinary_endpoint_denials(measured),
        "cgroup_write_open": {name: measured[name] for name in sorted(cgroups)},
        "cgroup_write_open_verified": ordinary_cgroup_denials(measured, observer_namespaces),
        "process_rights": {name: measured[name] for name in sorted(PROCESS_RIGHTS)},
        "process_rights_verified": stable_endpoints and ordinary_process_denials(measured),
        "process_targets": measured["independent_process_targets"],
        "launcher_invocation": measured["denial_launcher_invocation"],
        "job_namespace_links": {name: measured["ns_" + name] for name in NAMESPACE_TYPES} |
                               {"cgroup_membership": measured["sandbox_cgroup"]},
        "job_kernel_observation": measured["independent_job"],
        "host_canaries_observed": appeared,
        "mqueue": {"job_observation": measured["mqueue"], "host_mounted_before": mq_mounted,
                   "host_mounted_after": mq_mounted_after, "host_queue_seen": host_queue_seen},
        "host_canaries_removed": not any(os.path.lexists(path) for path in targets.values()),
    }
