"""Measure request refusals through the ordinary launcher in the disposable guest."""
from contextlib import contextmanager
import ctypes
import errno
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import struct
import subprocess
import time

from launcher_checks import CONFIG, JOBS, RUN_ROOT, SLICE, SOCKET, UNIT, check_config, job, populated, report
from gate_evidence import check_binding, encode
from admission_evidence import (
    CASES, EMPTY, LAUNCHER, ORDINARY_PEERS, PREFIX, SOCKET_FRAGMENT, SOCKET_UNIT, admission_verified,
    complete_socket_metadata, exact_failed_socket, expected_job_root_events, expected_refusal_messages, ordinary_admission_checks,
)
from launcher_measure import LAUNCHER_ARTIFACTS, job_processes, release_launcher_pins
from reference_observe import confirm_guest

JOURNAL = ("/usr/bin/journalctl", "--quiet", "--no-pager", "--boot", "--output=json")
UNIT_ROOTS = tuple(Path(path) for path in (
    "/etc/systemd/system.control", "/run/systemd/system.control", "/run/systemd/transient",
    "/etc/systemd/system", "/run/systemd/system", "/run/systemd/generator.early", "/run/systemd/generator",
    "/run/systemd/generator.late", "/etc/systemd/system.attached", "/run/systemd/system.attached",
    "/usr/local/lib/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system",
))
DROPINS = {
    "writ-job-launcher-.service.d", "writ-job-.service.d", "writ-.service.d", "writ-.socket.d",
    "writ-job-.socket.d", "writ-.slice.d",
    "writ-job-launcher@.service.d", "writ-job-launcher.socket.d", "writ.slice.d", "writ-jobs.slice.d", "service.d", "socket.d", "slice.d",
}
APPARMOR = Path("/etc/apparmor.d")
CONNECT_ERRNO = """
import json
import os
import socket
import sys

with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
    peer.settimeout(2)
    try:
        peer.connect(sys.argv[1])
    except OSError as error:
        print(json.dumps({
            "uid": os.getuid(), "euid": os.geteuid(),
            "gid": os.getgid(), "egid": os.getegid(), "errno": error.errno,
            "groups": sorted(os.getgroups()),
        }))
    else:
        raise SystemExit("ordinary socket admitted the observation connection")
"""
IN_EVENTS = {0x40: "moved_from", 0x80: "moved_to", 0x100: "created", 0x200: "deleted"}
IN_WATCH_MASK = sum(IN_EVENTS) | 0x400 | 0x800  # deletion or move of the inventory root
IN_ISDIR = 0x40000000
IN_RECORD = struct.Struct("iIII")
JOB_ROOT_EVENT_BUDGET = 65536


def capture(argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, check=True, capture_output=True,
                          text=True, timeout=25).stdout


def inventory(uid):
    if not JOBS.is_dir() or not (SLICE / "cgroup.events").is_file():
        raise ValueError("kernel or filesystem job inventory is unavailable")
    return {"job_pids": sorted(job_processes(uid)), "jobs_entries": sorted(
        entry.name for entry in JOBS.iterdir() if entry.name != "lost+found"),
        "slice_populated": populated(SLICE)}


def stable_inventory(uid):
    deadline = time.monotonic() + 3
    while True:
        snapshot = inventory(uid)
        if (snapshot == EMPTY or snapshot["job_pids"] or snapshot["jobs_entries"]
                or time.monotonic() >= deadline):
            return snapshot
        time.sleep(0.02)


@contextmanager
def watch_jobs_root():
    """Observe transient directory activity independently of launcher output."""
    libc = ctypes.CDLL(None, use_errno=True)
    descriptor = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if descriptor < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    try:
        watch = libc.inotify_add_watch(descriptor, os.fsencode(JOBS), IN_WATCH_MASK)
        if watch < 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        yield descriptor, watch
    finally:
        os.close(descriptor)


def job_root_events(descriptor, watch):
    events = []
    pending_bytes = 0
    while True:
        try:
            raw = os.read(descriptor, JOB_ROOT_EVENT_BUDGET)
        except BlockingIOError:
            return events
        if not raw:
            raise ValueError("jobs-root watch ended before its queue was drained")
        pending_bytes += len(raw)
        if pending_bytes > JOB_ROOT_EVENT_BUDGET:
            raise ValueError("jobs-root event budget exceeded")
        offset = 0
        while offset < len(raw):
            if len(raw) - offset < IN_RECORD.size:
                raise ValueError("incomplete jobs-root event header")
            wd, mask, _, length = IN_RECORD.unpack_from(raw, offset)
            offset += IN_RECORD.size
            action = IN_EVENTS.get(mask & ~IN_ISDIR)
            if wd != watch or not action or not length or offset + length > len(raw):
                raise ValueError("invalid or incomplete jobs-root event")
            name, terminator, _ = raw[offset:offset + length].partition(b"\0")
            offset += length
            if not name or not terminator:
                raise ValueError("jobs-root event lacks a terminated entry name")
            events.append({"action": action, "name": os.fsdecode(name), "directory": bool(mask & IN_ISDIR)})


def socket_metadata(group):
    path = Path(SOCKET)
    directory = path.parent.lstat()
    endpoint = path.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or (directory.st_uid, directory.st_gid) != (0, group)
            or stat.S_IMODE(directory.st_mode) != 0o750
            or not stat.S_ISSOCK(endpoint.st_mode) or (endpoint.st_uid, endpoint.st_gid) != (0, group)
            or stat.S_IMODE(endpoint.st_mode) != 0o660):
        raise ValueError("ordinary launcher socket or directory metadata differ")
    return {"directory_inode": directory.st_ino, "directory_device": [os.major(directory.st_dev), os.minor(directory.st_dev)],
            "socket_inode": endpoint.st_ino, "socket_device": [os.major(endpoint.st_dev), os.minor(endpoint.st_dev)],
            "socket_uid": endpoint.st_uid, "socket_gid": endpoint.st_gid, "socket_mode": "0660"}


def connect_as(account_name, account):
    raw = capture(["/usr/sbin/runuser", "-u", account_name, "--", "/usr/bin/python3",
                   "-I", "-c", CONNECT_ERRNO, SOCKET])
    measured = json.loads(raw)
    expected = {"uid": account.pw_uid, "euid": account.pw_uid, "gid": account.pw_gid,
                "egid": account.pw_gid, "groups": sorted(set(os.getgrouplist(account_name, account.pw_gid)))}
    if (type(measured) is not dict or set(measured) != expected.keys() | {"errno"}
            or any(measured[field] != value for field, value in expected.items())
            or type(measured["errno"]) is not int):
        raise ValueError("connection attempt did not retain the expected peer identity and errno")
    return measured


def socket_unit_state():
    return report(capture([
        "/usr/bin/systemctl", "show", SOCKET_UNIT,
        "--property=LoadState,ActiveState,SubState,Result,FragmentPath,DropInPaths,Listen,Accept,"
        "SocketUser,SocketGroup,SocketMode,DirectoryMode,RemoveOnStop,MaxConnections,"
        "TriggerLimitIntervalUSec,TriggerLimitBurst,"
        "PollLimitIntervalUSec,PollLimitBurst",
    ]))


def observe_failed_socket(uid, initial):
    """Observe an already-failed ordinary unit without inducing that state."""
    if not exact_failed_socket(initial):
        return {}
    before = stable_inventory(uid)
    if before != EMPTY:
        return {}
    with watch_jobs_root() as watch:
        observed = connect_as("writ", pwd.getpwnam("writ"))
        after = stable_inventory(uid)
        final = socket_unit_state()
        events = job_root_events(*watch)
    if (observed["errno"] not in {errno.ECONNREFUSED, errno.ENOENT}
            or final != initial or after != EMPTY or events):
        return {}
    return {"unit": SOCKET_UNIT, "state": final, "peer": observed,
            "before": before, "after": after, "jobs_root_events": events}


def trigger_socket_failure(uid):
    """Drive the pinned systemd trigger limit in a dedicated qualification guest."""
    initial = socket_unit_state()
    if exact_failed_socket(initial):
        return observe_failed_socket(uid, initial)
    if (initial.get("ActiveState"), initial.get("SubState")) != ("active", "listening"):
        return {}
    group = pwd.getpwnam("writ").pw_gid
    original_endpoint = socket_metadata(group)
    if stable_inventory(uid) != EMPTY:
        return {}
    closed = 0
    failed = {}
    try:
        with watch_jobs_root() as watch:
            deadline = time.monotonic() + 9
            for _ in range(26):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                    connection.settimeout(min(remaining, 0.5))
                    try:
                        connection.connect(SOCKET)
                        if connection.recv(1) == b"":
                            closed += 1
                    except OSError as error:
                        if error.errno in {errno.ENOENT, errno.ECONNREFUSED}:
                            break
                        if error.errno != errno.ECONNRESET and not isinstance(error, TimeoutError):
                            raise
            state = socket_unit_state()
            if state.get("Result") == "trigger-limit-hit" and not job_root_events(*watch):
                failed = observe_failed_socket(uid, state)
    finally:
        current = socket_unit_state()
        if current.get("ActiveState") == "failed":
            capture(["/usr/bin/systemctl", "reset-failed", SOCKET_UNIT])
            capture(["/usr/bin/systemctl", "start", SOCKET_UNIT])
    restored = socket_unit_state()
    restored_inventory = stable_inventory(uid)
    if failed and closed and restored == initial and restored_inventory == EMPTY:
        return failed | {"trigger_connections_closed": closed, "restored_state": restored,
                         "restored_inventory": restored_inventory, "original_socket": original_endpoint,
                         "restored_socket": socket_metadata(group)}
    return {}


def ordinary_peer_dac(uid):
    observations = {}
    errors = {}
    service = pwd.getpwnam("writ")
    socket_group = service.pw_gid
    for name, account_name in ORDINARY_PEERS.items():
        before = stable_inventory(uid)
        if before != EMPTY:
            errors[name] = {"before": before}
            break
        observed = None
        try:
            account = pwd.getpwnam(account_name)
            with watch_jobs_root() as watch:
                socket_before = socket_metadata(socket_group)
                measured = connect_as(account_name, account)
                socket_unchanged = socket_metadata(socket_group) == socket_before
                after = stable_inventory(uid)
                events = job_root_events(*watch)
            if (measured["errno"] == errno.EACCES and account.pw_uid not in {0, service.pw_uid}
                    and socket_group not in {account.pw_gid, *measured["groups"]}
                    and socket_unchanged and after == EMPTY and not events):
                observed = measured | {"socket": socket_before, "jobs_root_events": events}
            else:
                errors[name] = {"reason": "socket identity, peer groups, errno or jobs inventory differed"}
        except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
            errors[name] = {"reason": str(error)}
        after = stable_inventory(uid)
        if after != EMPTY:
            errors.setdefault(name, {})["after"] = after
            break
        if observed:
            observations[name] = observed | {"outcome": "socket_dac_refused", "before": before, "after": after}
    return observations, errors


def exact_refusal(name, result, records, pins):
    _, outcome, _ = CASES[name]
    hello = "0" if name == "before_hello" else "1"
    if (result.get("connected"), result.get("started"), result.get("outcome"),
            result.get("peer_uid"), result.get("hello")) != ("1", "0", outcome, "0", hello):
        return {}
    if hello == "1" and (result.get("hello_build") != "release"
                         or any(result.get(field) != value for field, value in pins.items())):
        return {}
    entries = [json.loads(line) for line in records.splitlines()]
    parent = "/" + str(SLICE.relative_to("/sys/fs/cgroup"))
    for entry in entries:
        if (entry.get("_UID") != "0" or entry.get("_EXE") != LAUNCHER
                or not UNIT.fullmatch(entry.get("_SYSTEMD_UNIT", ""))
                or entry.get("_SYSTEMD_CGROUP") != parent + "/" + entry["_SYSTEMD_UNIT"]
                or not re.fullmatch(r"[0-9a-f]{32}", entry.get("_SYSTEMD_INVOCATION_ID", ""))
                or not re.fullmatch(r"[1-9][0-9]*", entry.get("_PID", ""))):
            return {}
    identities = {(entry["_SYSTEMD_UNIT"], entry["_SYSTEMD_INVOCATION_ID"], entry["_PID"]) for entry in entries}
    if len(identities) != 1:
        return {}
    unit, invocation, pid = identities.pop()
    if hello == "1" and UNIT.fullmatch(unit)[1] != result.get("instance"):
        return {}
    messages = [entry.get("MESSAGE", "") for entry in entries]
    if not expected_refusal_messages(name, messages):
        return {}
    return {"unit": unit, "invocation": invocation, "launcher_pid": pid, "outcome": outcome,
            "messages": messages, "hello": hello, "started": result["started"],
            "release_digests": {field: result[field] for field in pins} if hello == "1" else {}}


@contextmanager
def request_case(binding, name, maxima):
    label = "admit-" + name.replace("_", "-")
    profile = "qualification-unsupported" if name == "unknown_profile" else "busybox"
    limits = {"wall_time_ms": maxima["wall_time_ms"] + 1} if name == "limit_above" else None
    # The fixture advertises a valid inert workload. Each request alters just the property under test.
    with job(binding, label, limits=limits, runtime_profile=profile) as argv:
        request = Path(argv[-1])
        payload = json.loads(request.read_bytes())
        fixture = RUN_ROOT / ("run-" + payload["job_id"]) / "fixture"
        try:
            if name == "bad_job_id":
                payload["job_id"] = "Invalid_Job"
                request.write_text(json.dumps(payload))
            if name == "symlink_source":
                fixture.symlink_to("prog")
            if name == "foreign_source":
                fixture.touch(mode=0o640, exist_ok=False)
            if name == "acl_source":
                fixture.write_bytes(b"qualification-only\n")
                account = pwd.getpwnam("writ")
                os.chown(fixture, account.pw_uid, account.pw_gid)
                fixture.chmod(0o640)
                capture(["/usr/bin/setfacl", "-m", "u:writ-job:r", fixture])
            if name == "hardlink_source":
                fixture.hardlink_to(fixture.with_name("prog"))
            yield argv + ["--mode", CASES[name][0], "--deadline", "20"]
        finally:
            fixture.unlink(missing_ok=True)


def effective_dropins():
    return {unit: capture(["/usr/bin/systemctl", "show", "--property=DropInPaths", "--value", unit]).strip()
            for unit in (SOCKET_UNIT, "writ-job-launcher@qualification-inventory.service",
                         "writ-jobs.slice", "writ.slice")}


def static_findings(unit_roots, apparmor):
    findings = set()
    for directory in unit_roots:
        try:
            for path in directory.iterdir():
                if path.name in DROPINS or re.fullmatch(r"writ-job-launcher@.*\.service\.d", path.name):
                    findings.add(str(path))
        except FileNotFoundError:
            continue
    for name in ("writ-bwrap", "writ-job-child"):
        local = apparmor / "local" / name
        if os.path.lexists(local):
            findings.add(str(local))
    for line in (apparmor / "writ-bwrap").read_text().splitlines():
        directive = line.strip().removeprefix("#")
        if directive.startswith("include") and directive[len("include"):].strip() != "<tunables/global>":
            findings.add("AppArmor " + line.strip())
    return sorted(findings)


def request_refusals(binding):
    """Return each measured case. An absent case is incomplete qualification."""
    check_binding(binding)
    confirm_guest()
    check_config()
    config = json.loads(CONFIG.read_bytes())
    if (not 0 < config["deadlines_ms"]["request"] < 15000
            or "qualification-unsupported" in {item["id"] for item in config["runtime_profiles"]}):
        raise ValueError("test prerequisites differ from the ordinary launcher profile")
    uid = pwd.getpwnam("writ-job").pw_uid
    pins = release_launcher_pins()
    if not pins:
        raise ValueError("launcher executable is unavailable or unprotected")
    initial_socket = socket_unit_state()
    cases = {}
    errors = {}
    for name in CASES:
        if initial_socket.get("ActiveState") == "failed":
            break
        observed = {}
        try:
            with watch_jobs_root() as (descriptor, watch):
                before = stable_inventory(uid)
                if before != EMPTY:
                    errors[name] = {"before": before}
                    break
                with request_case(binding, name, config["maxima"]) as argv:
                    cursor = json.loads(capture([*JOURNAL, "-n", "1"]))["__CURSOR"]
                    result = report(capture(argv))
                    capture(["/usr/bin/journalctl", "--sync"])
                    entries = capture([*JOURNAL, "--after-cursor", cursor, f"_EXE={LAUNCHER}", "_UID=0"])
                observed = exact_refusal(name, result, entries, pins)
                after = stable_inventory(uid)
                events = job_root_events(descriptor, watch)
                if not observed:
                    errors[name] = {"reason": "launcher response or journal identity differed"}
                elif not expected_job_root_events(name, observed["unit"], events):
                    errors[name] = {"reason": "unexpected jobs-root activity", "jobs_root_events": events}
                    observed = {}
                else:
                    observed["jobs_root_events"] = events
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            errors[name] = {"reason": str(error)}
            break
        if observed and after == EMPTY:
            cases[name] = observed | {"before": before, "after": after}
        if after != EMPTY:
            errors.setdefault(name, {})["after"] = after
            break
    peer_dac, peer_errors = ordinary_peer_dac(uid)
    final_socket = socket_unit_state()
    failed_socket = {}
    try:
        with watch_jobs_root() as watch:
            failed_socket = trigger_socket_failure(uid)
            events = job_root_events(*watch)
        if failed_socket:
            failed_socket["transition_jobs_root_events"] = events
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        failed_socket = {"error": str(error)}
    if release_launcher_pins() != pins:
        raise ValueError("launcher executable identities changed during admission observation")
    return {"binding": binding, "request_cases": cases, "missing_request_cases": sorted(CASES.keys() - cases.keys()),
            "case_errors": errors, "peer_dac": peer_dac, "peer_dac_errors": peer_errors,
            "socket_state": {"before": initial_socket, "after": final_socket},
            "failed_socket_observation": failed_socket,
            "effective_dropins": effective_dropins(), "static_findings": static_findings(UNIT_ROOTS, APPARMOR),
            "release_digests": pins}
