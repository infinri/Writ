"""Observe the installed daemon refusing a genuinely unmapped Unix peer."""

import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import tempfile
import time

from deployment_report import ACTIVE_CONFIG, SERVICED, read_control_file
from gate_evidence import check_binding
from launcher_measure import process_exited, service_pid
from reference_observe import confirm_guest
from runner_client import json_object

AGENT = "writ-agent"
RUNNER_CLIENT = "/opt/writ-ci/guest/runner_client.py"
SYSTEMCTL = "/usr/bin/systemctl"
JOURNALCTL = "/usr/bin/journalctl"
OVERFLOW_UID = 65534
SYSTEM_SLICE = Path("/sys/fs/cgroup/system.slice")

# The real configured agent opens only the synthetic socket and reads one byte.
# It sends no data, so EOF cannot have resulted from parsing a request.
CONNECT = r"""
import json
import os
import socket
import struct
import sys

with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(5)
    client.connect(sys.argv[1])
    server = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    print(json.dumps({"connector_pid": os.getpid(), "connector_uid": os.geteuid(),
                      "connector_gid": os.getegid(), "server": server,
                      "closed_without_input": client.recv(1) == b""}))
"""


def command(arguments, *, timeout=10, **options):
    return subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=True, timeout=timeout, **options).stdout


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


def verify_maps(host_ns, receiver_ns, uid_map, gid_map, service, agent):
    if (host_ns == receiver_ns or agent.pw_uid in {0, OVERFLOW_UID, service.pw_uid}
            or translated(uid_map, agent.pw_uid) is not None
            or translated(uid_map, service.pw_uid) != service.pw_uid
            or translated(gid_map, service.pw_gid) != service.pw_gid):
        raise ValueError("receiver does not exclude the real agent uid and preserve its own identity")


def validate_refusal(records, unit, invocation, receiver_pid, service_uid, connector_pid):
    target = f"writ-serviced: Host refused uid {OVERFLOW_UID} pid {connector_pid}: Overflow"
    entries = [entry for entry in records if entry.get("MESSAGE") == target]
    if len(entries) != 1 or any(entries[0].get(key) != value for key, value in {
        "_SYSTEMD_UNIT": unit, "_SYSTEMD_INVOCATION_ID": invocation, "_PID": str(receiver_pid),
        "_UID": str(service_uid), "_EXE": SERVICED,
    }.items()):
        raise ValueError("no exact service-side overflow refusal for the connecting process")
    return entries[0]["MESSAGE"]


def advisory_config(state, sockets, ordinary, service, agent):
    bindings = ordinary["host_bindings"]
    if (ordinary["service"] != {"uid": service.pw_uid, "gid": service.pw_gid}
            or ordinary.get("runner") is not None or len(bindings) != 1
            or bindings[0]["uid"] != agent.pw_uid):
        raise ValueError("expected the ordinary single-agent advisory configuration")
    return {
        "contract": "writ-service-config/1", "service": ordinary["service"],
        "identities": ordinary["identities"], "host_bindings": bindings,
        "ledger": str(state / "ledger.db"), "snapshots": str(state / "snapshots.db"),
        "keys": {"dir": str(state / "keys")},
        "sockets": {"host": str(sockets / "host.sock"), "admin": str(sockets / "admin.sock")},
    }


def receipt(agent):
    raw = command(["/usr/sbin/runuser", "-u", agent, "--", "/usr/bin/python3", "-EBs",
                   RUNNER_CLIENT, "--timeout", "5", "status", "peercontrol-" + secrets.token_hex(16)])
    if json_object(raw) != {"ok": True, "status": None}:
        raise ValueError("ordinary production agent endpoint did not return a scoped receipt")


def unit_identity(unit):
    raw = command([SYSTEMCTL, "show", unit,
                   "--property=MainPID,InvocationID,ActiveState,ControlGroup,DropInPaths"])
    values = dict(line.split("=", 1) for line in raw.decode("ascii").splitlines())
    pid, invocation = values.get("MainPID", ""), values.get("InvocationID", "")
    if (values.get("ActiveState") != "active" or not re.fullmatch(r"[1-9][0-9]*", pid)
            or not re.fullmatch(r"[0-9a-f]{32}", invocation)
            or values.get("ControlGroup") != f"/system.slice/{unit}"
            or values.get("DropInPaths") != ""):
        return None
    return int(pid), invocation


def open_receiver(unit, socket_path):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        identity = unit_identity(unit)
        if identity is not None and socket_path.exists():
            return identity
        time.sleep(0.05)
    raise ValueError("namespaced service did not bind its isolated host socket")


def binary_identity(pid):
    return (Path("/proc") / str(pid) / "exe").stat()


def same_inode(first, second):
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def verify_stopped(unit, descriptor):
    result = subprocess.run([SYSTEMCTL, "show", unit, "--property=LoadState,ActiveState,ControlGroup"],
                            check=False, timeout=5, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    values = dict(line.split("=", 1) for line in result.stdout.decode("ascii").splitlines())
    if ((values.get("LoadState"), values.get("ActiveState"), values.get("ControlGroup")) not in {
            ("not-found", "inactive", ""), ("loaded", "inactive", "")
        } or not SYSTEM_SLICE.is_dir() or os.path.lexists(SYSTEM_SLICE / unit)
            or (descriptor is not None and not process_exited(descriptor, 2000))):
        raise ValueError("isolated receiver cleanup could not be independently verified")


def observe_peer_overflow(binding):
    """Read a production refusal from a separate, synthetic receiving namespace."""
    check_binding(binding)
    confirm_guest()
    if Path("/proc/sys/kernel/overflowuid").read_text().strip() != str(OVERFLOW_UID):
        raise ValueError("guest kernel overflow uid differs from J-2")
    production_pid = service_pid()
    if production_pid is None:
        raise ValueError("ordinary production daemon is unavailable")
    production_fd = os.pidfd_open(production_pid)
    try:
        if service_pid() != production_pid or process_exited(production_fd):
            raise ValueError("ordinary production daemon changed before observation")
        result = observe_fixture(binding, production_pid)
        if service_pid() != production_pid or process_exited(production_fd):
            raise ValueError("ordinary production daemon changed during observation")
        return result
    finally:
        os.close(production_fd)


def observe_fixture(binding, production_pid):
    service = pwd.getpwnam("writ")
    agent = pwd.getpwnam(AGENT)
    access_group = grp.getgrnam("writ-agents").gr_gid
    groups = os.getgrouplist(AGENT, agent.pw_gid)
    if access_group not in groups:
        raise ValueError("configured agent lacks its ordinary socket access group")
    host_ns = Path("/proc/self/ns/user").readlink()
    if (Path("/proc/1/ns/user").readlink() != host_ns
            or (Path("/proc") / str(production_pid) / "ns/user").readlink() != host_ns):
        raise ValueError("observer and ordinary daemon must use the guest initial user namespace")
    production_binary = binary_identity(production_pid)
    ordinary = json_object(read_control_file(ACTIVE_CONFIG))
    receipt(AGENT)

    with tempfile.TemporaryDirectory(prefix="writ-peer-", dir="/run") as directory:
        base = Path(directory)
        # FileKeySource opens each ancestor as a directory. The private
        # state and key directories below still require the service UID.
        base.chmod(0o755)
        state, sockets = base / "state", base / "sockets"
        for path, mode in ((state, 0o700), (state / "keys", 0o700), (sockets, 0o711)):
            path.mkdir(mode=mode)
            os.chown(path, service.pw_uid, service.pw_gid)
            path.chmod(mode)
        config = base / "service.json"
        with config.open("xb") as output:
            output.write(json.dumps(advisory_config(state, sockets, ordinary, service, agent)).encode("ascii"))
            os.fchmod(output.fileno(), 0o644)
        command([SERVICED, "--init", "--config", config], user=service.pw_uid,
                group=service.pw_gid, extra_groups=[], timeout=20)
        unit = base.name + ".service"
        host_socket = sockets / "host.sock"
        descriptor = None
        try:
            command(["/usr/bin/systemd-run", "--quiet", "--collect", f"--unit={unit}",
                     "--property=Type=exec", "--property=PrivateUsers=yes", "--property=User=writ",
                     "--property=Group=writ", "--property=SupplementaryGroups=",
                     "--property=NoNewPrivileges=yes",
                     "--property=CapabilityBoundingSet=", "--property=PrivateDevices=yes",
                     "--property=ProtectHome=yes", "--property=ProtectSystem=strict",
                     "--property=RestrictNamespaces=yes", "--property=RestrictAddressFamilies=AF_UNIX",
                     "--property=KillMode=control-group", "--property=TimeoutStopSec=15",
                     "--property=RuntimeMaxSec=60", f"--property=ReadWritePaths={state} {sockets}",
                     SERVICED, "--config", config])
            receiver_pid, invocation = open_receiver(unit, host_socket)
            descriptor = os.pidfd_open(receiver_pid)
            if not same_inode(production_binary, binary_identity(receiver_pid)):
                raise ValueError("receiver executable differs from the running production daemon")
            process = Path("/proc") / str(receiver_pid)
            receiver_ns = (process / "ns/user").readlink()
            uid_map = parse_map((process / "uid_map").read_text())
            gid_map = parse_map((process / "gid_map").read_text())
            verify_maps(host_ns, receiver_ns, uid_map, gid_map, service, agent)
            info = host_socket.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != service.pw_uid:
                raise ValueError("isolated host socket is not the installed receiver's socket")
            os.chown(host_socket, service.pw_uid, access_group, follow_symlinks=False)
            host_socket.chmod(0o660)
            with subprocess.Popen(["/usr/bin/python3", "-I", "-c", CONNECT, host_socket],
                                  user=agent.pw_uid, group=agent.pw_gid, extra_groups=groups,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as connector:
                try:
                    stdout, _ = connector.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    connector.kill()
                    connector.wait(timeout=5)
                    raise
                if connector.returncode != 0 or json_object(stdout) != {
                    "connector_pid": connector.pid, "connector_uid": agent.pw_uid,
                    "connector_gid": agent.pw_gid, "server": [receiver_pid, service.pw_uid, service.pw_gid],
                    "closed_without_input": True,
                }:
                    raise ValueError("real agent did not observe immediate fixture EOF")
                connector_pid = connector.pid
            command([JOURNALCTL, "--sync"])
            lines = command([JOURNALCTL, "--quiet", "--no-pager", "--output=json",
                             f"_SYSTEMD_INVOCATION_ID={invocation}"], timeout=12).splitlines()
            message = validate_refusal([json_object(line) for line in lines], unit, invocation,
                                       receiver_pid, service.pw_uid, connector_pid)
            if (process_exited(descriptor) or unit_identity(unit) != (receiver_pid, invocation)
                    or str(receiver_pid) not in (SYSTEM_SLICE / unit / "cgroup.procs").read_text().splitlines()
                    or not same_inode(info, host_socket.lstat())
                    or (process / "ns/user").readlink() != receiver_ns
                    or parse_map((process / "uid_map").read_text()) != uid_map
                    or not same_inode(production_binary, binary_identity(receiver_pid))):
                raise ValueError("receiver identity changed during overflow measurement")
        finally:
            try:
                command([SYSTEMCTL, "stop", unit], timeout=20)
                verify_stopped(unit, descriptor)
            finally:
                if descriptor is not None:
                    os.close(descriptor)
    if os.path.lexists(base) or service_pid() != production_pid:
        raise ValueError("isolated fixture residue or change to the ordinary production service")
    receipt(AGENT)
    with Path(SERVICED).open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    return {
        "run_id": binding["run_id"], "source_sha": binding["source_sha"], "receiver_unit": unit,
        "receiver_pid": receiver_pid, "invocation": invocation, "ordinary_pid": production_pid,
        "agent_uid": agent.pw_uid, "connector_pid": connector_pid, "observed_uid": OVERFLOW_UID,
        "receiver_uid_map": [list(row) for row in uid_map], "receiver_gid_map": [list(row) for row in gid_map],
        "receiver_user_namespace": str(receiver_ns), "ordinary_user_namespace": str(host_ns),
        "service_binary_sha256": digest, "journal_refusal": message,
        "closed_without_input": True, "cleanup_verified": True,
    }
