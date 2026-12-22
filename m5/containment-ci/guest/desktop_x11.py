"""Exercise an explicit X11 grant on a disposable test display."""
import os
from pathlib import Path
import secrets
import re
import socket
import stat
import struct
import subprocess
import tempfile
import time

XVFB = "/usr/bin/Xvfb"
XAUTH = "/usr/bin/xauth"
XHOST = "/usr/bin/xhost"
XDPYINFO = "/usr/bin/xdpyinfo"
DISPLAY = re.compile(r":([0-9]{1,5})(?:\.[0-9]+)?")
NO_COOKIE = """import os, socket, struct, sys
agent, owner = map(int, sys.argv[1:3])
if os.getresuid() != (agent,) * 3:
    raise SystemExit(2)
address = sys.argv[3]
if address.startswith("@"):
    address = "\\0" + address[1:]
with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(2)
    client.connect(address)
    pid, uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != owner:
        raise SystemExit(2)
    client.sendall(struct.pack("<BBHHHHH", ord("l"), 0, 11, 0, 0, 0, 0))
    with client.makefile("rb") as response:
        header = response.read(8)
        if len(header) != 8:
            raise SystemExit(2)
        status, reason_size, major, minor, words = struct.unpack("<BBHHH", header)
        if status != 0 or major != 11 or minor != 0 or not 0 < reason_size <= words * 4 <= 4096:
            raise SystemExit(2)
        data = response.read(words * 4)
        if len(data) != words * 4 or b"protocol specified" not in data[:reason_size].lower():
            raise SystemExit(2)
    print(pid)
"""


def run_on_display(user, display, authority, *command, input_text=None):
    return subprocess.run(
        ["/usr/sbin/runuser", "-u", user.pw_name, "--", "/usr/bin/env", "-i",
         f"DISPLAY={display}", f"XAUTHORITY={authority}", *command],
        input=input_text, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=5,
    ).returncode


def owned_display(number, pid, uid):
    path = f"/tmp/.X11-unix/X{number}"
    try:
        for address in (path, "\0" + path):
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(1)
                client.connect(address)
                peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                actual_pid, actual_uid, _ = struct.unpack("3i", peer)
                if (actual_pid, actual_uid) != (pid, uid):
                    return False
        return True
    except OSError:
        return False


def x11_session_access(desktop, agent, display, authority, *, executable=None):
    match = DISPLAY.fullmatch(display)
    if match is None or not authority.is_absolute() or authority.resolve(strict=True) != authority:
        return {"x11_session": "unverified"}
    info = authority.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != desktop.pw_uid:
        return {"x11_session": "unverified"}
    if run_on_display(desktop, display, str(authority), XDPYINFO) != 0:
        return {"x11_session": "unverified"}
    query = subprocess.run(
        ["/usr/sbin/runuser", "-u", desktop.pw_name, "--", "/usr/bin/env", "-i",
         "LC_ALL=C", f"DISPLAY={display}", f"XAUTHORITY={authority}", XHOST],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
    )
    policy = query.stdout.strip().splitlines()
    authority_check = subprocess.run(
        ["/usr/sbin/runuser", "-u", agent.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
         """import os, sys
if os.getresuid() != (int(sys.argv[1]),) * 3:
    raise SystemExit(2)
try:
    os.close(os.open(sys.argv[2], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK))
except PermissionError:
    raise SystemExit(3)
""",
         str(agent.pw_uid), authority],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
    )
    endpoints = {}
    path = f"/tmp/.X11-unix/X{match[1]}"
    for name, address in (("filesystem", path), ("abstract", "@" + path)):
        check = subprocess.run(
            ["/usr/sbin/runuser", "-u", agent.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
             NO_COOKIE, str(agent.pw_uid), str(desktop.pw_uid), address],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
        )
        pid = check.stdout.strip()
        if check.returncode or not pid.isascii() or not pid.isdecimal():
            endpoints[name] = {"authorization": "unverified", "address": address}
        else:
            endpoints[name] = {"authorization": "denied", "address": address, "pid": int(pid)}
    current = authority.lstat()
    if (info.st_dev, info.st_ino, info.st_uid, info.st_ctime_ns) != (
            current.st_dev, current.st_ino, current.st_uid, current.st_ctime_ns):
        return {"x11_session": "changed during collection"}
    pids = {endpoint.get("pid") for endpoint in endpoints.values()}
    if executable is not None:
        if len(pids) != 1 or None in pids:
            return {"x11_session": "unverified"}
        pid = next(iter(pids))
        if (Path("/proc") / str(pid) / "exe").readlink().name != executable:
            return {"x11_session": "unverified"}
    return {"x11_endpoints": endpoints,
            "xhost_policy": ("enabled with empty allowlist" if query.returncode == 0 and policy == [
                "access control enabled, only authorized clients can connect"] else "unverified"),
            "xauthority_read": {0: "reachable", 3: "denied"}.get(authority_check.returncode, "unverified")}


def x11_grant_control(desktop, agent):
    if not all(os.access(program, os.X_OK) for program in (XVFB, XAUTH, XHOST, XDPYINFO)):
        return "missing"
    number = 100 + secrets.randbelow(900)
    if any(os.path.lexists(path) for path in (f"/tmp/.X{number}-lock", f"/tmp/.X11-unix/X{number}")):
        return "unverified"
    display = f":{number}"
    with tempfile.TemporaryDirectory(prefix="writ-x11-") as root:
        os.chown(root, desktop.pw_uid, desktop.pw_gid)
        authority = str(Path(root) / "auth")
        if run_on_display(
            desktop, display, authority, XAUTH, "-q", "-f", authority,
            input_text=f"add {display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n",
        ) != 0:
            return "unverified"
        with subprocess.Popen(
            [XVFB, display, "-nolisten", "tcp", "-noreset", "-auth", authority,
             "-screen", "0", "320x240x24"],
            user=desktop.pw_uid, group=desktop.pw_gid, extra_groups=[],
            env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as server:
            try:
                deadline = time.monotonic() + 5
                while (
                    server.poll() is None and time.monotonic() < deadline
                    and not owned_display(number, server.pid, desktop.pw_uid)
                ):
                    time.sleep(0.1)
                if (server.poll() is not None
                        or not owned_display(number, server.pid, desktop.pw_uid)
                        or run_on_display(desktop, display, authority, XDPYINFO) != 0
                        or run_on_display(agent, display, "/dev/null", XDPYINFO) == 0):
                    return "unverified"
                grant = f"si:localuser:{agent.pw_name}"
                if run_on_display(desktop, display, authority, XHOST, "+" + grant) != 0:
                    return "unverified"
                try:
                    reachable = run_on_display(agent, display, "/dev/null", XDPYINFO) == 0
                finally:
                    revoked = run_on_display(desktop, display, authority, XHOST, "-" + grant) == 0
                if (reachable and revoked and server.poll() is None
                        and run_on_display(desktop, display, authority, XDPYINFO) == 0
                        and run_on_display(agent, display, "/dev/null", XDPYINFO) != 0):
                    return "detected"
                return "unverified"
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        server.kill()
