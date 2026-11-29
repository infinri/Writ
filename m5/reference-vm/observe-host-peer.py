#!/usr/bin/env python3
"""Observe kernel peer credentials on the already-active reference VM socket."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys
import time


ENDPOINT = Path("/run/writ/host.sock")
CREDENTIALS = struct.Struct("@iII")
TIMEOUT = 3


def show(unit, *properties):
    output = subprocess.check_output(
        ["systemctl", "show", "--no-pager", f"--property={','.join(properties)}", unit],
        text=True,
        timeout=TIMEOUT,
    )
    fields = dict(line.split("=", 1) for line in output.splitlines())
    if fields.keys() != set(properties):
        raise ValueError(f"missing systemd properties for {unit}")
    return fields


def snapshot():
    listener = show(
        "writ-host.socket", "ActiveState", "SubState", "FragmentPath", "DropInPaths",
        "ActiveEnterTimestampMonotonic", "InvocationID", "NeedDaemonReload",
    )
    worker = show(
        "writ.service", "ActiveState", "SubState", "FragmentPath", "DropInPaths",
        "MainPID", "InvocationID", "NeedDaemonReload",
    )
    for unit, states in [(listener, {"listening", "running"}), (worker, {"running"})]:
        if unit["ActiveState"] != "active" or unit["SubState"] not in states:
            raise ValueError("socket and worker must already be active")
        if unit["DropInPaths"] or not unit["FragmentPath"]:
            raise ValueError("expected a pinned unit fragment without drop-ins")
        if unit["NeedDaemonReload"] != "no":
            raise ValueError("systemd loaded unit may differ from the unit fragment")
        unit["fragment_sha256"] = hashlib.sha256(
            Path(unit["FragmentPath"]).read_bytes()
        ).hexdigest()
        invocation = unit["InvocationID"]
        if not re.fullmatch("[0-9a-f]{32}", invocation) or invocation == "0" * 32:
            raise ValueError("missing unit invocation")
    if int(worker["MainPID"]) <= 0:
        raise ValueError("missing worker process")
    if int(listener["ActiveEnterTimestampMonotonic"]) <= 0:
        raise ValueError("missing socket activation timestamp")
    inode = ENDPOINT.lstat()
    if not stat.S_ISSOCK(inode.st_mode):
        raise ValueError("expected the reference socket inode")
    return {
        "socket_unit": listener,
        "service_unit": worker,
        "endpoint": {
            "device": inode.st_dev,
            "inode": inode.st_ino,
            "uid": inode.st_uid,
            "gid": inode.st_gid,
            "mode": f"{stat.S_IMODE(inode.st_mode):04o}",
        },
    }


def credentials(connection):
    pid, uid, gid = CREDENTIALS.unpack(
        connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, CREDENTIALS.size)
    )
    return {"pid": pid, "uid": uid, "gid": gid}


def observe(expected):
    if os.geteuid() != expected.agent_uid or expected.agent_uid == expected.service_uid:
        raise ValueError("run under the expected dedicated agent UID")

    systemd = subprocess.check_output(
        ["systemctl", "--version"], text=True, timeout=TIMEOUT
    ).splitlines()[0]
    before = snapshot()
    if any(
        before[unit]["fragment_sha256"] != pin
        for unit, pin in [
            ("socket_unit", expected.socket_sha256),
            ("service_unit", expected.service_sha256),
        ]
    ):
        raise ValueError("unit fragment differs from the approved deployment")
    endpoint = before["endpoint"]
    if (endpoint["uid"], endpoint["gid"], endpoint["mode"]) != (
        expected.service_uid, expected.socket_gid, "0660",
    ):
        raise ValueError("unexpected endpoint owner, group or mode")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        deadline = time.monotonic() + TIMEOUT
        connection.settimeout(TIMEOUT)
        connection.connect(str(ENDPOINT))
        connected = credentials(connection)
        connection.shutdown(socket.SHUT_WR)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("peer close deadline expired")
        connection.settimeout(remaining)
        if connection.recv(1, socket.MSG_PEEK):
            raise ValueError("unexpected application data before EOF")
        after_eof = credentials(connection)
    if snapshot() != before:
        raise ValueError("unit or inode changed during the observation")
    if connected != after_eof:
        raise ValueError("connected credentials changed across peer closure")
    return {
        "expected_service_uid": expected.service_uid,
        "kernel": os.uname().release,
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "systemd": systemd,
        "client": {"uid": os.geteuid(), "gid": os.getegid(), "groups": os.getgroups()},
        "deployment": before,
        "peer_at_connect": connected,
        "peer_after_eof": after_eof,
    }


def unit_sha256(value):
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("expected a lowercase SHA-256 digest")
    return value


def nonroot_id(value):
    uid = int(value)
    if not 0 < uid < 2**32 - 1:
        raise argparse.ArgumentTypeError("expected a nonzero Linux identity")
    return uid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-uid", type=nonroot_id, required=True)
    parser.add_argument("--service-uid", type=nonroot_id, required=True)
    parser.add_argument("--socket-gid", type=nonroot_id, required=True)
    parser.add_argument("--socket-sha256", type=unit_sha256, required=True)
    parser.add_argument("--service-sha256", type=unit_sha256, required=True)
    expected = parser.parse_args()
    try:
        print(json.dumps(observe(expected), sort_keys=True))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"host peer observation refused: {error}")
