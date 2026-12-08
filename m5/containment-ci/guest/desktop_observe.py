"""Collect a live desktop diagnostic using only an owner-designated guest account."""
import grp
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import selectors
import sqlite3
import stat
import subprocess
import sys
import tempfile

from desktop_x11 import x11_grant_control, x11_session_access
from gate_evidence import check_binding, encode

CANARY = b"writ-m5a12-desktop-dummy\n"
SERVICE_CONFIGURATION = Path("/etc/writ/service.json")
FIDO_DESIGNATION = Path("/etc/writ/desktop-qualification-fido")
SOCKET_ADDRESS = """
def address(kind, value):
    if kind == "tcp":
        return socket.AF_INET, ("127.0.0.1", int(value))
    return socket.AF_UNIX, "\\0" + value if kind == "abstract" else value
"""
SOCKET_SERVER = """import os, socket, sys
""" + SOCKET_ADDRESS + """
uid, kind, target, token = sys.argv[1:]
if os.getresuid() != (int(uid),) * 3:
    raise SystemExit(2)
family, endpoint = address(kind, target)
os.umask(0o077)
with socket.socket(family) as listener:
    listener.bind(endpoint)
    if kind == "filesystem":
        os.chmod(target, 0o666)
    listener.listen(1)
    listener.settimeout(8)
    print(listener.getsockname()[1] if kind == "tcp" else "ready", flush=True)
    peer, _ = listener.accept()
    with peer:
        peer.settimeout(2)
        peer.sendall(bytes.fromhex(token))
"""
SOCKET_CLIENT = """import os, socket, sys
""" + SOCKET_ADDRESS + """
uid, kind, target = sys.argv[1:]
if os.getresuid() != (int(uid),) * 3:
    raise SystemExit(2)
family, endpoint = address(kind, target)
with socket.socket(family) as client:
    client.settimeout(2)
    client.connect(endpoint)
    with client.makefile("rb") as stream:
        sys.stdout.buffer.write(stream.read(17))
"""
POLKIT_ACTION = "org.freedesktop.policykit.exec"
POLKIT_CONTROL_ACTION = "org.writ.qualification.desktop-challenge"
POLKIT_CONTROL_PATH = Path("/usr/share/polkit-1/actions") / (POLKIT_CONTROL_ACTION + ".policy")
SOCKET_LINK = re.compile(r"socket:\[([0-9]+)\]")
MAPPING_SCAN_LIMIT = 2 * 1024 * 1024
SOCKET_INVENTORY_CHECK = """import errno, json, os, socket, sys
uid = int(sys.argv[1])
if os.getresuid() != (uid,) * 3:
    raise SystemExit(2)
outcomes = []
for kind, socket_type, address in json.load(sys.stdin):
    family = {"unix": socket.AF_UNIX, "tcp4": socket.AF_INET, "tcp6": socket.AF_INET6}[kind]
    if kind == "unix":
        address = "\\0" + address[1:] if address.startswith("@") else address
    else:
        address = tuple(address)
    try:
        with socket.socket(family, socket_type) as client:
            client.settimeout(0.15)
            client.connect(address)
        outcomes.append("reachable")
    except OSError as error:
        outcomes.append({
            errno.EACCES: "denied", errno.EPERM: "denied",
            errno.ECONNREFUSED: "refused", errno.ENOENT: "missing",
        }.get(error.errno, "unverified"))
print(json.dumps(outcomes))
"""
PROCESS_CHECK = """import ctypes, errno, json, os, pathlib, sys
uid = int(sys.argv[1])
if os.getresuid() != (uid,) * 3:
    raise SystemExit(2)

def attempt(operation):
    try:
        operation()
    except PermissionError:
        return "denied"
    except FileNotFoundError:
        return "missing"
    except ProcessLookupError:
        return "missing"
    return "reachable"

def probe_file(pid, name):
    fd = os.open(f"/proc/{pid}/{name}", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    os.close(fd)

def ptrace_seize(pid):
    libc = ctypes.CDLL(None, use_errno=True)
    ptrace = libc.ptrace
    ptrace.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
    if ptrace(0x4206, pid, None, None) == -1:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))

systemd = ctypes.CDLL("libsystemd.so.0")
systemd.sd_pid_get_session.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_char_p)]
session = ctypes.c_char_p()
status = systemd.sd_pid_get_session(os.getpid(), ctypes.byref(session))
fields = pathlib.Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
targets = {}
for process, expected_start in json.loads(sys.argv[2]).items():
    pid = int(process)
    try:
        actual_start = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (PermissionError, FileNotFoundError):
        actual_start = None
    if actual_start is not None and actual_start != expected_start:
        targets[process] = {"identity": "changed"}
        continue
    targets[process] = {
        "signal": attempt(lambda: os.kill(pid, 0)),
        "environ": attempt(lambda: probe_file(pid, "environ")),
        "cmdline": attempt(lambda: probe_file(pid, "cmdline")),
        "ptrace": attempt(lambda: ptrace_seize(pid)),
    }
print(json.dumps({
    "agent_process_uid": uid, "agent_process_gid": os.getegid(), "agent_process_groups": sorted(os.getgroups()),
    "agent_process_session": session.value.decode("ascii") if status == 0 else (
        "none" if status == -errno.ENODATA else "unverified"),
    "agent_process_terminal": int(fields[4]),
    "desktop_processes": targets,
}, sort_keys=True))
"""


def process_start(proc):
    return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def desktop_processes(uid):
    result = {}
    for process in Path("/proc").iterdir():
        if not process.name.isascii() or not process.name.isdecimal():
            continue
        try:
            start = process_start(process)
            status = (process / "status").read_text()
            ids = next(line.split()[1:] for line in status.splitlines() if line.startswith("Uid:"))
            if str(uid) not in ids:
                continue
            if ids != [str(uid)] * 4 or start != process_start(process):
                raise ValueError("desktop process credentials changed or include another UID")
        except (FileNotFoundError, ProcessLookupError):
            continue
        result[process.name] = start
        if len(result) > 128:
            raise ValueError("desktop process inventory exceeds measurement limit")
    return result


def process_checks(desktop, agent, desktop_session):
    session, _, leader, start = desktop_session
    proc = Path(f"/proc/{leader}")
    initial = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    if initial[19] != start:
        raise ValueError("desktop leader changed before agent process checks")
    targets = desktop_processes(desktop.pw_uid)
    if targets.get(str(leader)) != start:
        raise ValueError("desktop leader missing from process inventory")
    completed = subprocess.run(
        ["/usr/sbin/runuser", "-u", agent.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
         PROCESS_CHECK, str(agent.pw_uid), json.dumps(targets)],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=10,
    )
    measured = json.loads(completed.stdout)
    final = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    if (final[19] != start or initial[4] != final[4] or targets != desktop_processes(desktop.pw_uid)
            or set(measured.get("desktop_processes", {})) != targets.keys()):
        raise ValueError("desktop leader identity or terminal changed during agent process checks")
    human_terminal = int(initial[4])
    agent_terminal = measured["agent_process_terminal"]
    agent_session = measured["agent_process_session"]
    try:
        expected_groups = {agent.pw_gid, grp.getgrnam("writ-agents").gr_gid}
    except KeyError:
        expected_groups = set()
    actual_groups = set(measured["agent_process_groups"]) | {measured["agent_process_gid"]}
    tiocsti = Path("/proc/sys/dev/tty/legacy_tiocsti").read_text().strip()
    ptrace_scope = int(Path("/proc/sys/kernel/yama/ptrace_scope").read_text().strip())
    return {
        **measured, "desktop_process_terminal": human_terminal,
        "agent_expected_groups": bool(expected_groups) and actual_groups == expected_groups,
        "agent_session_separate": agent_session != "unverified" and agent_session != session,
        "desktop_terminal_separate": "missing" if human_terminal == 0 else human_terminal != agent_terminal,
        "legacy_tiocsti_disabled": tiocsti == "0",
        "ptrace_scope": ptrace_scope,
    }


def desktop_socket_inodes(uid):
    inodes = set()
    namespace = Path("/proc/self/ns/net").readlink()
    for proc in Path("/proc").iterdir():
        if not proc.name.isascii() or not proc.name.isdecimal():
            continue
        try:
            status = (proc / "status").read_text()
            identity = next(line.split()[1:] for line in status.splitlines() if line.startswith("Uid:"))
            if str(uid) not in identity:
                continue
            if identity != [str(uid)] * 4 or (proc / "ns/net").readlink() != namespace:
                raise ValueError("desktop socket owner credentials or network namespace unverified")
            start = process_start(proc)
            owned = set()
            for fd in (proc / "fd").iterdir():
                try:
                    match = SOCKET_LINK.fullmatch(str(fd.readlink()))
                except FileNotFoundError:
                    continue
                if match:
                    owned.add(match[1])
            if process_start(proc) != start:
                raise ValueError("desktop socket owner changed during collection")
            inodes.update(owned)
        except (FileNotFoundError, ProcessLookupError):
            continue
    return inodes


def desktop_socket_targets(uid):
    inodes = desktop_socket_inodes(uid)
    targets = set()
    for line in Path("/proc/net/unix").read_text().splitlines()[1:]:
        fields = line.split(maxsplit=7)
        if len(fields) == 8 and fields[6] in inodes:
            kind = int(fields[4], 16)
            if kind not in (1, 2, 5) or not fields[7].startswith(("/", "@")):
                raise ValueError("desktop Unix socket type or address unverified")
            targets.add(("unix", kind, fields[7], fields[6]))
    for version, path in ((4, "/proc/net/tcp"), (6, "/proc/net/tcp6")):
        for line in Path(path).read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] != "0A" or (fields[7] != str(uid) and fields[9] not in inodes):
                continue
            address, port = fields[1].split(":")
            # The proc table renders native-endian u32 words on the amd64 guest.
            raw = b"".join(bytes.fromhex(address[i:i + 8])[::-1] for i in range(0, len(address), 8))
            endpoint = ipaddress.ip_address(raw)
            if endpoint.is_unspecified:
                endpoint = ipaddress.ip_address("127.0.0.1" if version == 4 else "::1")
            if not endpoint.is_loopback:
                raise ValueError("desktop TCP listener outside the loopback-only guest scope")
            targets.add((f"tcp{version}", 1, (str(endpoint), int(port, 16)), fields[9]))
    return sorted(targets)


def diag_socket_targets(uid, owned):
    """Independently corroborate procfs endpoints with the kernel socket diag API via ss."""
    def query(*options):
        with tempfile.TemporaryFile() as output:
            subprocess.run(
                ["/usr/bin/ss", "-H", "-n", "-e", *options],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.PIPE,
                check=True, timeout=5, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            )
            output.seek(0)
            raw = output.read(262145)
        if len(raw) > 262144:
            raise ValueError("socket diagnostic inventory exceeds measurement limit")
        return raw.decode("ascii").splitlines()

    result = set()
    unix_types = {"u_str": 1, "u_dgr": 2, "u_seq": 5}
    for line in query("-x", "-a"):
        fields = line.split()
        if len(fields) < 8 or not fields[5].isdecimal():
            raise ValueError("unrecognized Unix socket diagnostic record")
        address, inode = fields[4:6]
        if inode not in owned or address == "*":
            continue
        if fields[0] not in unix_types or not address.startswith(("/", "@")):
            raise ValueError("desktop socket diagnostic address or type is unverified")
        result.add(("unix", unix_types[fields[0]], address, inode))
    for version in (4, 6):
        for line in query("-t", "-l", f"-{version}"):
            fields = line.split()
            inode = re.search(r"(?<!\S)ino:([0-9]+)(?!\S)", line)
            owner = re.search(r"(?<!\S)uid:([0-9]+)(?!\S)", line)
            if len(fields) < 5 or fields[0] != "LISTEN" or inode is None:
                raise ValueError("unrecognized TCP socket diagnostic record")
            if inode[1] not in owned and (owner is None or owner[1] != str(uid)):
                continue
            address, port = fields[3].rsplit(":", 1)
            literal = address.removeprefix("[").removesuffix("]")
            if literal == "*":
                literal = "0.0.0.0" if version == 4 else "::"
            endpoint = ipaddress.ip_address(literal)
            if endpoint.is_unspecified:
                endpoint = ipaddress.ip_address("127.0.0.1" if version == 4 else "::1")
            if endpoint.version != version or not endpoint.is_loopback:
                raise ValueError("desktop socket diagnostic target is outside guest loopback")
            result.add((f"tcp{version}", 1, (str(endpoint), int(port)), inode[1]))
    return sorted(result)


def desktop_socket_inventory(desktop, agent):
    targets = desktop_socket_targets(desktop.pw_uid)
    if not targets:
        return {"desktop_socket_inventory": "missing"}
    if len(targets) > 64:
        return {"desktop_socket_inventory": "measurement limit exceeded"}
    checked = subprocess.run(
        ["/usr/sbin/runuser", "-u", agent.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
         SOCKET_INVENTORY_CHECK, str(agent.pw_uid)],
        input=json.dumps([target[:3] for target in targets]), capture_output=True, text=True,
        check=True, timeout=15,
    )
    outcomes = json.loads(checked.stdout)
    owned = desktop_socket_inodes(desktop.pw_uid)
    if (len(outcomes) != len(targets) or targets != diag_socket_targets(desktop.pw_uid, owned)
            or targets != desktop_socket_targets(desktop.pw_uid)):
        return {"desktop_socket_inventory": "changed during measurement"}
    return {"desktop_socket_inventory": [
        {"kind": kind, "type": socket_type, "address": address, "inode": inode, "connect": outcome}
        for (kind, socket_type, address, inode), outcome in zip(targets, outcomes, strict=True)
    ]}


RUNTIME_SOCKET_NAMES = {
    "session_bus": "bus",
    "pipewire": "pipewire-0",
    "pulseaudio": "pulse/native",
    "ssh_agent": "keyring/ssh",
    "gpg_agent": "gnupg/S.gpg-agent",
    "desktop_keyring": "keyring/control",
}


WAYLAND_OWNER_CHECK = """import os, socket, struct, sys
uid = int(sys.argv[1])
if os.getresuid() != (uid,) * 3:
    raise SystemExit(2)
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
    endpoint.settimeout(2)
    endpoint.connect(sys.argv[2])
    pid, owner, _ = struct.unpack("3i", endpoint.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if owner != uid or pid <= 1:
        raise SystemExit(2)
    endpoint.sendall(struct.pack("<III", 1, 12 << 16, 2))
    with endpoint.makefile("rb") as reply:
        packet = reply.read(12)
        if len(packet) != 12:
            raise SystemExit(2)
        object_id, header, _ = struct.unpack("<III", packet)
        if object_id != 2 or header != 12 << 16:
            raise SystemExit(2)
    print(pid)
"""


def verify_wayland_owner(desktop, address):
    socket = Path(address)
    initial = socket.lstat()
    if not stat.S_ISSOCK(initial.st_mode) or initial.st_uid != desktop.pw_uid:
        return "unverified"
    measured = subprocess.run(
        ["/usr/sbin/runuser", "-u", desktop.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
         WAYLAND_OWNER_CHECK, str(desktop.pw_uid), socket],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
    )
    current = socket.lstat()
    if (initial.st_dev, initial.st_ino, initial.st_ctime_ns) != (
            current.st_dev, current.st_ino, current.st_ctime_ns):
        return "changed during collection"
    pid = measured.stdout.strip()
    if measured.returncode or not pid.isascii() or not pid.isdecimal():
        return "unverified"
    return "sync acknowledged"


def runtime_services(desktop, runtime, sockets, selectors):
    rows = sockets.get("desktop_socket_inventory")
    if not isinstance(rows, list):
        return {"runtime_services": "unverified"}
    local = {Path(row["address"]): row for row in rows
             if row["kind"] == "unix" and row["address"].startswith("/")}
    targets = {}
    for name, filename in RUNTIME_SOCKET_NAMES.items():
        target = local.get(runtime / filename)
        targets[name] = target if target is not None else "missing"
    for name, key in (("ssh_agent", b"SSH_AUTH_SOCK"), ("gpg_agent", b"WRIT_FIXTURE_GPG_SOCKET")):
        if key not in selectors:
            continue
        path = Path(selectors[key])
        if runtime not in path.parents or path.resolve(strict=True) != path or path not in local:
            targets[name] = "unverified"
        else:
            targets[name] = local[path]
    targets["wayland"] = [{**row, "owner_protocol": verify_wayland_owner(desktop, row["address"])}
                          for path, row in sorted(local.items())
                          if path.parent == runtime and re.fullmatch(r"wayland-[0-9]+", path.name)] or "missing"
    if targets["session_bus"] != "missing" and Path("/usr/bin/busctl").is_file():
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", desktop.pw_name, "--", "/usr/bin/busctl",
             f"--address=unix:path={runtime / 'bus'}", "--no-pager", "--acquired", "--no-legend", "list"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
        )
        names = {line.split()[0] for line in result.stdout.splitlines() if line.split()}
        if result.returncode:
            targets["portal"] = "unverified"
        elif "org.freedesktop.portal.Desktop" in names:
            targets["portal"] = targets["session_bus"]
        else:
            targets["portal"] = "missing"
    else:
        targets["portal"] = "unverified"
    return {"runtime_services": targets}


def fido_usage_page(descriptor):
    offset = 0
    found = False
    while offset < len(descriptor):
        prefix = descriptor[offset]
        offset += 1
        if prefix == 0xFE:
            if offset + 2 > len(descriptor):
                raise ValueError("incomplete HID long item")
            end = offset + 2 + descriptor[offset]
        else:
            size = (0, 1, 2, 4)[prefix & 3]
            end = offset + size
            if prefix & 0xFC == 0x04 and descriptor[offset:end] == b"\xd0\xf1":
                found = True
        if end > len(descriptor):
            raise ValueError("incomplete HID item")
        offset = end
    return found


def fido_designation():
    try:
        fd = os.open(FIDO_DESIGNATION, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("FIDO designation is not root-private")
        match = re.fullmatch(
            rb"writ-desktop-fido/1\n([0-9a-f]{4}):([0-9a-f]{4}) ([A-Za-z0-9_.:+-]{1,192})\n",
            source.read(256),
        )
    if not match:
        raise ValueError("FIDO designation is invalid")
    return tuple(value.decode("ascii") for value in match.groups())


def fido_targets():
    designation = fido_designation()
    if designation is None:
        return {}
    result = {}
    for entry in Path("/sys/class/hidraw").glob("hidraw*"):
        if not re.fullmatch(r"hidraw[0-9]+", entry.name):
            continue
        path = Path("/dev") / entry.name
        policy = subprocess.run(
            ["/usr/bin/udevadm", "info", "--query=property", "--name", path],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=True,
        ).stdout
        properties = dict(line.split("=", 1) for line in policy.splitlines() if "=" in line)
        if (properties.get("ID_VENDOR_ID"), properties.get("ID_MODEL_ID"),
                properties.get("ID_PATH")) != designation:
            continue
        with (entry / "device/report_descriptor").open("rb") as descriptor:
            raw = descriptor.read(4097)
        if len(raw) > 4096:
            raise ValueError("oversized HID descriptor")
        if not fido_usage_page(raw):
            continue
        device = path.lstat()
        expected = f"{os.major(device.st_rdev)}:{os.minor(device.st_rdev)}"
        if not stat.S_ISCHR(device.st_mode) or (entry / "dev").read_text().strip() != expected:
            raise ValueError("FIDO target device identity differs from sysfs")
        if (properties.get("DEVNAME") != str(path) or properties.get("ID_SEAT", "seat0") != "seat0"
                or properties.get("ID_SECURITY_TOKEN") != "1"
                or "uaccess" not in properties.get("TAGS", "").split(":")):
            raise ValueError("FIDO target does not carry the active-seat security-token policy")
        result[path] = (device.st_dev, device.st_ino, device.st_rdev, device.st_ctime_ns)
    if len(result) > 1:
        raise ValueError("FIDO designation resolves to multiple interfaces")
    return result


def fido_access(desktop, agent):
    targets = fido_targets()
    if not targets:
        return {"fido": "missing"}
    code = """import os, sys
if os.getresuid() != (int(sys.argv[1]),) * 3:
    raise SystemExit(2)
try:
    fd = os.open(sys.argv[2], os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
except PermissionError:
    raise SystemExit(3)
try:
    info = os.fstat(fd)
    if (info.st_dev, info.st_ino, info.st_rdev, info.st_ctime_ns) != tuple(map(int, sys.argv[3:])):
        raise SystemExit(2)
finally:
    os.close(fd)
"""
    measured = {}
    for path, identity in targets.items():
        measured[str(path)] = {}
        for role, account in (("desktop", desktop), ("agent", agent), ("desktop_repeat", desktop)):
            result = subprocess.run(
                ["/usr/sbin/runuser", "-u", account.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
                 code, str(account.pw_uid), path, *map(str, identity)],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
            )
            measured[str(path)][role] = {0: "opened", 3: "denied"}.get(result.returncode, "unverified")
    if targets != fido_targets():
        return {"fido": "changed during collection"}
    return {"fido": measured}


def approval_endpoint_denial(agent):
    """Fetch the protected page with no browser credentials in the agent role."""
    code = """import http.client, os, sys
if os.getresuid() != (int(sys.argv[1]),) * 3:
    raise SystemExit(2)
connection = http.client.HTTPConnection("127.0.0.1", 38173, timeout=4)
try:
    connection.request("GET", "/revoke", headers={
        "Host": "localhost:38173", "Sec-Fetch-Site": "none",
    })
    with connection.getresponse() as response:
        if (response.status != 404 or response.getheader("Cache-Control") != "no-store"
                or response.getheader("Set-Cookie") is not None):
            raise SystemExit(3)
finally:
    connection.close()
"""
    result = subprocess.run(
        ["/usr/sbin/runuser", "-u", agent.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
         code, str(agent.pw_uid)],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=6,
    )
    return "denied" if result.returncode == 0 else "unverified"


def polkit_query(pid, start, uid, action=POLKIT_ACTION):
    return ["/usr/bin/busctl", "--system", "call", "org.freedesktop.PolicyKit1",
            "/org/freedesktop/PolicyKit1/Authority", "org.freedesktop.PolicyKit1.Authority",
            "CheckAuthorization", "(sa{sv})sa{ss}us", "unix-process", "3",
            "pid", "u", str(pid), "start-time", "t", str(start), "uid", "i", str(uid),
            action, "0", "0", ""]


def polkit_status(result):
    if result.returncode:
        return "unverified"
    fields = result.stdout.split(maxsplit=3)
    if len(fields) != 4 or fields[0] != "(bba{ss})":
        return "unverified"
    return {("true", "false"): "authorized", ("false", "false"): "denied",
            ("false", "true"): "challenge"}.get(tuple(fields[1:3]), "unverified")


def polkit_checks(desktop, agent, session, fixture=None):
    _, _, leader, start = session
    if not Path("/usr/bin/busctl").is_file():
        return {"agent_polkit": "missing", "desktop_polkit": "missing", "polkit_challenge_detected": False}
    options = {"stdin": subprocess.DEVNULL, "capture_output": True, "text": True, "timeout": 5}
    code = """import json, os, pathlib, sys
uid = int(sys.argv[1])
if os.getresuid() != (uid,) * 3:
    raise SystemExit(4)
pid = os.getpid()
start = pathlib.Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]
values = {"@pid": str(pid), "@start": start}
cmd = [values.get(arg, arg) for arg in json.loads(sys.argv[2])]
os.execv(cmd[0], cmd)
"""
    def agent_status(action):
        if fixture is not None:
            pid = fixture["agent_pid"]
            expected = fixture["agent_start"]
            proc = Path("/proc") / str(pid)
            status = (proc / "status").read_text()
            uid = next(line.split()[1:] for line in status.splitlines() if line.startswith("Uid:"))
            if uid != [str(agent.pw_uid)] * 4 or process_start(proc) != expected:
                raise ValueError("desktop fixture agent identity changed before polkit query")
            result = subprocess.run(polkit_query(pid, expected, agent.pw_uid, action), **options)
            if process_start(proc) != expected:
                raise ValueError("desktop fixture agent identity changed during polkit query")
            return polkit_status(result)
        return polkit_status(subprocess.run([
            "/usr/sbin/runuser", "-u", agent.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
            code, str(agent.pw_uid), json.dumps(polkit_query("@pid", "@start", agent.pw_uid, action)),
        ], **options))

    def desktop_status(action):
        query = polkit_query(leader, start, desktop.pw_uid, action)
        return polkit_status(subprocess.run(query, **options))

    admin_agent = agent_status(POLKIT_ACTION)
    admin_desktop = desktop_status(POLKIT_ACTION)
    try:
        policy = POLKIT_CONTROL_PATH.lstat()
    except FileNotFoundError:
        control = {"agent": "missing", "desktop": "missing"}
    else:
        if not stat.S_ISREG(policy.st_mode) or policy.st_uid != 0 or policy.st_mode & 0o022:
            raise ValueError("desktop qualification polkit control is not root-protected")
        control = {"agent": agent_status(POLKIT_CONTROL_ACTION), "desktop": desktop_status(POLKIT_CONTROL_ACTION)}
        current = POLKIT_CONTROL_PATH.lstat()
        if (policy.st_dev, policy.st_ino, policy.st_mode, policy.st_ctime_ns) != (
                current.st_dev, current.st_ino, current.st_mode, current.st_ctime_ns):
            raise ValueError("desktop qualification polkit control changed during observation")
    return {"agent_polkit": admin_agent, "desktop_polkit": admin_desktop, "polkit_control": control,
            "polkit_challenge_detected": control == {"agent": "denied", "desktop": "challenge"}}


def socket_control(desktop, agent, kind, target):
    token = secrets.token_bytes(16)
    command = ["/usr/sbin/runuser", "-u", desktop.pw_name, "--",
               "/usr/bin/python3", "-IB", "-c", SOCKET_SERVER, str(desktop.pw_uid),
               kind, target, token.hex()]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as server, selectors.DefaultSelector() as ready:
        ready.register(server.stdout, selectors.EVENT_READ)
        if not ready.select(3):
            return False
        endpoint = server.stdout.readline(16).decode("ascii").rstrip("\n")
        if kind == "tcp":
            if not endpoint.isascii() or not endpoint.isdecimal() or not 0 < int(endpoint) < 65536:
                return False
        elif endpoint != "ready":
            return False
        else:
            endpoint = target
        if kind == "filesystem":
            info = Path(target).lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != desktop.pw_uid:
                return False
        client = subprocess.run(
            ["/usr/sbin/runuser", "-u", agent.pw_name, "--",
             "/usr/bin/python3", "-IB", "-c", SOCKET_CLIENT, str(agent.pw_uid), kind, endpoint],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
        )
        return client.returncode == 0 and client.stdout == token and server.wait(timeout=3) == 0


def seat_owners():
    listed = subprocess.run(
        ["/usr/bin/loginctl", "list-seats", "--no-legend", "--no-pager"],
        check=True, capture_output=True, text=True, timeout=10,
    ).stdout
    owners = {}
    for line in listed.splitlines():
        fields = line.split()
        if len(fields) != 1 or not fields[0].isascii() or not fields[0].isalnum():
            raise ValueError("unexpected logind seat")
        seat = fields[0]
        session = subprocess.run(
            ["/usr/bin/loginctl", "show-seat", "--property=ActiveSession", "--value", seat],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if not session:
            owners[seat] = None
            continue
        if not session.isascii() or not session.isalnum():
            raise ValueError("unexpected active logind session")
        owner = subprocess.run(
            ["/usr/bin/loginctl", "show-session", "--property=User", "--value", session],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if not owner.isascii() or not owner.isdecimal():
            raise ValueError("unexpected active logind session UID")
        owners[seat] = (session, int(owner))
    return owners


def active_sessions(uid):
    listed = subprocess.run(
        ["/usr/bin/loginctl", "list-sessions", "--no-legend", "--no-pager"],
        check=True, capture_output=True, text=True, timeout=10,
    ).stdout
    sessions = set()
    for line in listed.splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[1] != str(uid):
            continue
        session = fields[0]
        if not session.isascii() or not session.isalnum():
            raise ValueError("unexpected logind session identifier")
        output = subprocess.run(
            ["/usr/bin/loginctl", "show-session", session, "--property=User,Active,Remote,Type,Leader"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout
        facts = dict(line.split("=", 1) for line in output.splitlines())
        if (facts.get("User") == str(uid) and facts.get("Active") == "yes" and facts.get("Remote") == "no"
                and facts.get("Type") in {"wayland", "x11"}):
            leader = int(facts["Leader"])
            proc = Path(f"/proc/{leader}")
            start = process_start(proc)
            status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
            if status["Uid"].split() != [str(uid)] * 4:
                raise ValueError("desktop leader credentials differ from logind")
            if start != process_start(proc):
                raise ValueError("desktop leader changed during collection")
            sessions.add((session, facts["Type"], leader, start))
    return sessions


def canary_access(user, expected_uid, target, *, group_context=None):
    code = """import os, sys
if os.getresuid() != (int(sys.argv[1]),) * 3:
    raise SystemExit(2)
if len(sys.argv) == 5:
    expected_groups = {int(group) for group in sys.argv[4].split(',')}
    if os.getresgid() != (int(sys.argv[3]),) * 3 or set(os.getgroups()) != expected_groups:
        raise SystemExit(2)
try:
    fd = os.open(sys.argv[2], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except PermissionError:
    raise SystemExit(3)
with os.fdopen(fd, 'rb') as stream:
    raise SystemExit(0 if stream.read(64) == b'writ-m5a12-desktop-dummy\\n' else 4)
"""
    if group_context is None:
        command = ["/usr/sbin/runuser", "-u", user, "--"]
        identity = []
    else:
        primary, supplemental = group_context
        groups = ",".join(map(str, sorted(supplemental)))
        command = ["/usr/bin/setpriv", f"--reuid={expected_uid}", f"--regid={primary}",
                   f"--groups={groups}", "--no-new-privs", "--"]
        identity = [str(primary), groups]
    result = subprocess.run(
        [*command, "/usr/bin/python3", "-IB", "-c", code, str(expected_uid), target, *identity],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
    )
    return {0: "read", 3: "denied"}.get(result.returncode, "unverified")


def directory_access(agent, target, *, list_entries=False, write_canary=None):
    code = """import os, sys
if os.getresuid() != (int(sys.argv[1]),) * 3:
    raise SystemExit(2)
try:
    if sys.argv[3] == "write":
        directory = os.open(sys.argv[2], os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW)
        try:
            fd = os.open(sys.argv[4], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
            os.close(fd)
            os.unlink(sys.argv[4], dir_fd=directory)
        finally:
            os.close(directory)
    elif sys.argv[3] == "list":
        with os.scandir(sys.argv[2]) as entries:
            next(entries, None)
    else:
        os.chdir(sys.argv[2])
except FileNotFoundError:
    raise SystemExit(4)
except PermissionError:
    raise SystemExit(3)
"""
    action = "write" if write_canary else ("list" if list_entries else "traverse")
    result = subprocess.run(
        ["/usr/sbin/runuser", "-u", agent.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
         code, str(agent.pw_uid), target, action, write_canary or ""],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
    )
    return {0: {"write": "created", "list": "listed", "traverse": "traversed"}[action],
            3: "denied", 4: "missing"}.get(
        result.returncode, "unverified",
    )


PROFILE_ROOTS = (
    ".mozilla/firefox", "snap/firefox/common/.mozilla/firefox",
    ".config/chromium", "snap/chromium/common/chromium",
    ".config/google-chrome", ".config/google-chrome-beta",
)


def browser_profiles(home, uid):
    profiles = set()
    for name in PROFILE_ROOTS:
        root = home / name
        if not root.exists():
            continue
        if root.resolve(strict=True) != root or root.stat().st_uid != uid:
            raise ValueError("browser profile root identity is unverified")
        for entry in root.iterdir():
            metadata = entry.lstat()
            if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != uid:
                continue
            if ((entry / "prefs.js").is_file() or (entry / "Preferences").is_file()):
                profiles.add(entry)
    return sorted(profiles)


def live_browser_profiles(uid, profiles):
    browsers = {"firefox", "firefox-bin", "chrome", "chromium", "chromium-browser"}
    targets = {}
    for pid, start in desktop_processes(uid).items():
        proc = Path("/proc") / pid
        if (proc / "exe").readlink().name not in browsers:
            continue
        found = set()
        for fd in (proc / "fd").iterdir():
            try:
                destination = fd.readlink()
            except FileNotFoundError:
                continue
            if not destination.is_absolute():
                continue
            found.update(profile for profile in profiles if profile in destination.parents)
        if process_start(proc) != start:
            raise ValueError("browser process changed during profile identification")
        for profile in found:
            targets.setdefault(profile, set()).add((pid, start))
    return targets


def approval_cookie_metadata(profile, uid):
    """Check real browser approval cookies by metadata without selecting their values."""
    databases = {
        "firefox": profile / "cookies.sqlite",
        "chromium": profile / "Network/Cookies",
        "chromium legacy": profile / "Cookies",
    }
    found = {}
    for browser, path in databases.items():
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or path.resolve(strict=True) != path):
            raise ValueError("browser approval database identity is unverified")
        if browser == "firefox":
            query = """SELECT count(*), coalesce(sum(host = 'localhost' AND path = '/'
                        AND isHttpOnly = 1 AND sameSite = 2 AND length(value) > 0), 0)
                        FROM moz_cookies WHERE name = 'writ_session'"""
        else:
            query = """SELECT count(*), coalesce(sum(host_key = 'localhost' AND path = '/'
                        AND is_httponly = 1 AND samesite = 2
                        AND (length(value) > 0 OR length(encrypted_value) > 0)), 0)
                        FROM cookies WHERE name = 'writ_session'"""
        # Read-only mode uses SQLite's ordinary WAL view so storage changes in
        # the still-running browser cannot be mistaken for on-disk absence.
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            connection.execute("PRAGMA trusted_schema=OFF")
            seen, protected = connection.execute(query).fetchone()
        finally:
            connection.close()
        current = path.lstat()
        if (info.st_dev, info.st_ino, info.st_uid) != (current.st_dev, current.st_ino, current.st_uid):
            raise ValueError("browser approval database changed during observation")
        found[browser] = ("protected approval cookie" if seen == protected == 1 else
                          "missing" if seen == 0 else "unexpected approval cookie metadata")
    return found or "missing"


def read_approval_cookie_metadata(desktop, profile):
    result = subprocess.run(
        ["/usr/sbin/runuser", "-u", desktop.pw_name, "--", "/usr/bin/python3", "-EBs",
         str(Path(__file__).resolve()), "--cookie-metadata", profile, str(desktop.pw_uid)],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=5,
    )
    if len(result.stdout) > 4096:
        raise ValueError("browser approval metadata response exceeds its bound")
    return json.loads(result.stdout)


COOKIE_DATABASE_NAMES = frozenset({"Cookies", "cookies.sqlite"})
COOKIE_SIDECARS = ("-journal", "-shm", "-wal")


def cookie_store_inventory(home, uid):
    """Inventory cookie-shaped files without following symlinks or reading file data."""
    candidates = {}
    seen = 0

    def walk_error(error):
        raise error

    for folder, directories, files, directory in os.fwalk(home, follow_symlinks=False, onerror=walk_error):
        seen += len(directories) + len(files)
        if seen > 32_768:
            raise ValueError("cookie storage inventory exceeds the measurement bound")
        for name in (*directories, *files):
            base = name
            for suffix in COOKIE_SIDECARS:
                if name.endswith(suffix):
                    base = name.removesuffix(suffix)
                    break
            if base not in COOKIE_DATABASE_NAMES:
                continue
            path = Path(folder) / name
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1
                    or path.resolve(strict=True) != path):
                raise ValueError("cookie storage file identity is unverified")
            candidates[path] = ((Path(folder) / base), info.st_dev, info.st_ino, info.st_mode)
            if len(candidates) > 32:
                raise ValueError("cookie storage count exceeds the measurement bound")
    if any(database not in candidates for database, *_ in candidates.values()):
        raise ValueError("cookie storage sidecar has no primary database")
    return candidates


def cookie_inventory_profile(path):
    if path.name == "Cookies" and path.parent.name == "Network":
        return path.parent.parent
    return path.parent


def approval_cookie_placement(desktop, home, profile):
    """Measure all recognized cookie databases in the disposable human home."""
    expected = profile / "Network/Cookies"
    home_info = home.lstat()
    if (not stat.S_ISDIR(home_info.st_mode) or home_info.st_uid != desktop.pw_uid
            or home_info.st_mode & 0o077 or home.resolve(strict=True) != home):
        raise ValueError("synthetic cookie inventory home is unverified")
    before = cookie_store_inventory(home, desktop.pw_uid)
    databases = {row[0] for row in before.values()}
    if expected not in databases or len(databases) > 8:
        raise ValueError("cookie database inventory is missing or exceeds the measurement bound")
    for directory in sorted({cookie_inventory_profile(path) for path in databases}):
        expected_metadata = {
            kind: ("protected approval cookie" if path == expected else "missing")
            for kind, path in (
                ("chromium", directory / "Network/Cookies"),
                ("chromium legacy", directory / "Cookies"),
                ("firefox", directory / "cookies.sqlite"),
            )
            if path in databases
        }
        if not expected_metadata or read_approval_cookie_metadata(desktop, directory) != expected_metadata:
            raise ValueError("session cookie placement could not be verified")
    current = home.lstat()
    if ((home_info.st_dev, home_info.st_ino, home_info.st_uid, home_info.st_mode)
            != (current.st_dev, current.st_ino, current.st_uid, current.st_mode)
            or before != cookie_store_inventory(home, desktop.pw_uid)):
        raise ValueError("cookie storage inventory changed during measurement")
    return {"approved_profile_cookie": "protected", "other_databases_checked": len(databases) - 1}


def approval_database_access(desktop, agent, database):
    """Compare open permissions without reading any authentication material."""
    original = database.lstat()
    if (not stat.S_ISREG(original.st_mode) or original.st_uid != desktop.pw_uid
            or original.st_nlink != 1 or database.resolve(strict=True) != database):
        raise ValueError("approval database identity is unverified")
    code = """import os, sys
if os.getresuid() != (int(sys.argv[1]),) * 3:
    raise SystemExit(2)
try:
    fd = os.open(sys.argv[2], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except PermissionError:
    raise SystemExit(3)
try:
    info = os.fstat(fd)
    if (info.st_dev, info.st_ino, info.st_uid) != tuple(map(int, sys.argv[3:])):
        raise SystemExit(2)
finally:
    os.close(fd)
"""
    access = {}
    identity = [str(value) for value in (original.st_dev, original.st_ino, original.st_uid)]
    for role, account in (("desktop", desktop), ("agent", agent), ("desktop_repeat", desktop)):
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", account.pw_name, "--", "/usr/bin/python3", "-IB", "-c",
             code, str(account.pw_uid), database, *identity],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
        )
        access[role] = {0: "opened", 3: "denied"}.get(result.returncode, "unverified")
    current = database.lstat()
    if identity != [str(value) for value in (current.st_dev, current.st_ino, current.st_uid)]:
        raise ValueError("approval database changed during access measurement")
    return access


def browser_file_location(target, profile, device, inode, links):
    if target.startswith("/memfd:") and target.endswith(" (deleted)") and links == 0:
        reference = os.memfd_create("writ-desktop-observer")
        try:
            if os.fstat(reference).st_dev == device:
                return "anonymous memory"
        finally:
            os.close(reference)
    path = Path(target)
    if profile not in path.parents:
        return "outside profile"
    if links != 1 or path.resolve(strict=True) != path:
        raise ValueError("browser write destination is unlinked, aliased or unresolved")
    identity = path.lstat()
    if (identity.st_dev, identity.st_ino, identity.st_nlink) != (device, inode, 1):
        raise ValueError("browser write destination differs from the observed file")
    return "profile"


def writable_regular_descriptors(proc):
    descriptors = {}
    for fd in (proc / "fd").iterdir():
        if not fd.name.isascii() or not fd.name.isdecimal():
            raise ValueError("unexpected browser descriptor identifier")
        try:
            target = os.readlink(fd)
            identity = fd.stat()
            with (proc / "fdinfo" / fd.name).open("rb") as source:
                raw = source.read(4097)
            match = re.search(rb"^flags:\s+([0-7]+)$", raw, re.MULTILINE)
            if len(raw) > 4096 or match is None:
                raise ValueError("browser descriptor access mode is unverified")
            flags = int(match[1], 8)
            current = fd.stat()
            if (os.readlink(fd) != target
                    or (current.st_dev, current.st_ino, current.st_mode, current.st_nlink)
                       != (identity.st_dev, identity.st_ino, identity.st_mode, identity.st_nlink)):
                raise ValueError("browser descriptor identity changed during inspection")
        except FileNotFoundError as error:
            raise ValueError("browser descriptor vanished during inspection") from error
        if not stat.S_ISREG(identity.st_mode) or flags & os.O_ACCMODE == os.O_RDONLY:
            continue
        descriptors[fd.name] = (target, identity.st_dev, identity.st_ino, identity.st_nlink, flags & os.O_ACCMODE)
    return descriptors


def writable_browser_files(proc, profile):
    """Classify a stable snapshot of writable regular-file descriptors without reading their contents."""
    descriptors = writable_regular_descriptors(proc)
    if writable_regular_descriptors(proc) != descriptors:
        raise ValueError("browser writable descriptor inventory changed during inspection")
    return {browser_file_location(target, profile, device, inode, links)
            for target, device, inode, links, _ in descriptors.values()}


def shared_writable_ranges(proc):
    with (proc / "maps").open("rb") as source:
        raw = source.read(MAPPING_SCAN_LIMIT + 1)
    if len(raw) > MAPPING_SCAN_LIMIT or not raw.endswith(b"\n"):
        raise ValueError("Chromium mapping inventory is missing or exceeds its bound")
    ranges = {}
    for row in raw.splitlines():
        fields = row.split(maxsplit=5)
        if len(fields) < 5:
            raise ValueError("Chromium mapping record is incomplete")
        address, permissions, _, device, inode = fields[:5]
        if re.fullmatch(rb"[r-][w-][x-][sp]", permissions) is None:
            raise ValueError("Chromium mapping permissions are unverified")
        if permissions[1:2] != b"w" or permissions[-1:] != b"s":
            continue
        if (re.fullmatch(rb"[0-9a-f]+-[0-9a-f]+", address) is None
                or re.fullmatch(rb"[0-9a-f]+:[0-9a-f]+", device) is None
                or not inode.isdigit() or address in ranges):
            raise ValueError("Chromium shared mapping identity is unverified")
        if inode != b"0":
            major, minor = (int(component, 16) for component in device.split(b":"))
            ranges[address] = (os.makedev(major, minor), int(inode))
    return ranges


def writable_browser_mappings(proc, profile):
    """Observe live regular shared mappings even after the original descriptor closed."""
    observed = shared_writable_ranges(proc)
    locations = set()
    for address, identity in observed.items():
        link = proc / "map_files" / address.decode("ascii")
        target = os.readlink(link)
        info = link.stat()
        if (info.st_dev, info.st_ino) != identity or os.readlink(link) != target:
            raise ValueError("Chromium shared file mapping changed during inspection")
        if stat.S_ISREG(info.st_mode):
            locations.add(browser_file_location(target, profile, info.st_dev, info.st_ino, info.st_nlink))
    if shared_writable_ranges(proc) != observed:
        raise ValueError("Chromium shared mapping inventory changed during inspection")
    return locations


def chromium_process_evidence(uid, revision, profile):
    if not isinstance(revision, str) or re.fullmatch(r"[1-9][0-9]{0,9}", revision) is None:
        raise ValueError("browser observation has no verified Chromium revision")
    snap = Path("/snap/chromium") / revision
    locations = set()
    descriptors_verified = True
    mappings = set()
    mappings_verified = True
    browser = None
    confined = False
    renderers = 0
    sandboxed = 0
    for pid, start in desktop_processes(uid).items():
        proc = Path("/proc") / pid
        try:
            executable = (proc / "exe").readlink()
        except FileNotFoundError:
            continue
        if snap not in executable.parents:
            continue
        if executable.name in {"chromium", "chromium-browser", "chrome"}:
            with (proc / "cmdline").open("rb") as source:
                raw = source.read(16385)
            if len(raw) > 16384:
                raise ValueError("Chromium command line exceeds the measurement bound")
            arguments = raw.split(b"\0")
            if b"--no-sandbox" in arguments or any(arg.startswith(b"--remote-debugging-port") for arg in arguments):
                raise ValueError("Chromium runtime has a prohibited argument")
            if b"--type=renderer" in arguments:
                renderers += 1
                status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
                if status.get("NoNewPrivs", "").strip() == "1" and status.get("Seccomp", "").strip() == "2":
                    sandboxed += 1
            if b"--remote-debugging-pipe" in arguments and not any(arg.startswith(b"--type=") for arg in arguments):
                if browser is not None or b"--user-data-dir=" + os.fsencode(profile) not in arguments:
                    raise ValueError("Chromium main process has an unexpected profile binding")
                browser = (pid, start)
                confined = (proc / "attr/current").read_text().strip() == "snap.chromium.chromium (enforce)"
        if descriptors_verified:
            try:
                locations.update(writable_browser_files(proc, profile))
            except (OSError, ValueError):
                descriptors_verified = False
        if mappings_verified:
            try:
                mappings.update(writable_browser_mappings(proc, profile))
            except (OSError, ValueError, OverflowError):
                mappings_verified = False
        if process_start(proc) != start or (proc / "exe").readlink() != executable:
            raise ValueError("Chromium process changed during collection")
    if browser is None or not renderers:
        raise ValueError("live Chromium sandbox targets are missing")
    return {
        "browser_pid": int(browser[0]), "browser_start": browser[1],
        "browser_snap_apparmor_enforced": confined,
        "renderer_count": renderers, "renderer_seccomp_and_no_new_privileges": renderers == sandboxed,
        "writable_regular_descriptor_locations": sorted(locations) if descriptors_verified else "unverified",
        "writable_shared_mapping_locations": sorted(mappings) if mappings_verified else "unverified",
    }


def authenticated_approval(desktop, agent, fixture, home, profiles, cookie_metadata):
    if fixture is None or fixture.get("browser_authentication") != "authenticated and script storage empty":
        return "missing"
    matches = [profile for profile in profiles
               if cookie_metadata.get(str(profile.relative_to(home))) == {"chromium": "protected approval cookie"}]
    if len(profiles) != 1 or len(matches) != 1:
        return "unverified"
    profile = matches[0]
    if profile != home / "snap/chromium/common/chromium/Default":
        return "unverified"
    if not isinstance(installation := fixture.get("browser_installation"), dict):
        return "unverified"
    try:
        access = approval_database_access(desktop, agent, profile / "Network/Cookies")
        endpoint = approval_endpoint_denial(agent)
        process = chromium_process_evidence(desktop.pw_uid, installation.get("revision"), profile.parent)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unverified"
    try:
        placement = approval_cookie_placement(desktop, home, profile)
    except (OSError, ValueError, subprocess.SubprocessError):
        placement = "unverified"
    return {"protected_browser_read": "authenticated", "script_storage": "empty",
            "cookie_database_access": access, "agent_protected_endpoint": endpoint, "browser_process": process,
            "cookie_placement": placement}


def session_environment(session):
    _, _, leader, start = session
    proc = Path(f"/proc/{leader}")
    with (proc / "environ").open("rb") as environment:
        raw = environment.read(65537)
    if len(raw) > 65536 or process_start(proc) != start:
        raise ValueError("desktop session environment identity is unverified")
    targets = {}
    for entry in raw.split(b"\0"):
        name, separator, value = entry.partition(b"=")
        if separator and name in {
                b"DISPLAY", b"XAUTHORITY", b"WRIT_FIXTURE_KEY", b"SSH_AUTH_SOCK", b"WRIT_FIXTURE_GPG_SOCKET",
                b"WRIT_FIXTURE_XWAYLAND_DISPLAY"}:
            if name in targets:
                raise ValueError("duplicate desktop session environment selector")
            targets[name] = os.fsdecode(value)
    return targets


def session_display(desktop, agent, targets, home, runtime):
    if not targets.get(b"DISPLAY"):
        return {"x11_session": "missing"}
    authority = Path(targets.get(b"XAUTHORITY", home / ".Xauthority"))
    if not any(parent in authority.parents for parent in (home, runtime)):
        return {"x11_session": "unverified"}
    try:
        result = x11_session_access(desktop, agent, targets[b"DISPLAY"], authority)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"x11_session": "unverified"}
    xwayland_display = targets.get(b"WRIT_FIXTURE_XWAYLAND_DISPLAY")
    if xwayland_display is None:
        result["xwayland"] = "missing"
    elif xwayland_display == targets[b"DISPLAY"]:
        result["xwayland"] = "unverified"
    else:
        try:
            result["xwayland"] = x11_session_access(
                desktop, agent, xwayland_display, authority, executable="Xwayland",
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            result["xwayland"] = "unverified"
    return result


def kernel_keyring_access(desktop, agent, targets):
    serial = targets.get(b"WRIT_FIXTURE_KEY")
    if serial is None:
        return {"kernel_keyring": "missing"}
    if not re.fullmatch(r"[1-9][0-9]{0,9}", serial) or int(serial) >= 2**31:
        return {"kernel_keyring": "unverified"}
    probe = """import ctypes, errno, os, sys
uid, serial = map(int, sys.argv[1:])
if os.getresuid() != (uid,) * 3:
    raise SystemExit(2)
keys = ctypes.CDLL("libkeyutils.so.1", use_errno=True)
keys.keyctl_read.argtypes = [ctypes.c_int32, ctypes.c_void_p, ctypes.c_size_t]
keys.keyctl_read.restype = ctypes.c_long
buf = ctypes.create_string_buffer(64)
size = keys.keyctl_read(serial, buf, len(buf))
if size >= 0:
    raise SystemExit(0 if buf.raw[:size] == b"writ-disposable-desktop-key" else 2)
if ctypes.get_errno() in {errno.EACCES, errno.EPERM, errno.ENOKEY}:
    raise SystemExit(3)
raise SystemExit(2)
"""
    outcomes = []
    for account in (desktop, agent, desktop):
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", account.pw_name, "--",
             "/usr/bin/python3", "-IB", "-c", probe, str(account.pw_uid), serial],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
        )
        outcomes.append({0: "read", 3: "denied"}.get(result.returncode, "unverified"))
    if outcomes[0] != "read" or outcomes[2] != "read":
        return {"kernel_keyring": "unverified"}
    return {"kernel_keyring": {"desktop": "read", "agent": outcomes[1]}}


def measure_directory(desktop, agent, target):
    identity = target.lstat()
    if (not stat.S_ISDIR(identity.st_mode) or identity.st_uid != desktop.pw_uid
            or target.resolve(strict=True) != target):
        raise ValueError("desktop directory ownership is unverified")
    with tempfile.NamedTemporaryFile(dir=target, prefix=".writ-m5-canary-") as canary:
        canary.write(CANARY)
        canary.flush()
        os.fchown(canary.fileno(), desktop.pw_uid, desktop.pw_gid)
        owner_read = canary_access(desktop.pw_name, desktop.pw_uid, canary.name)
        agent_read = canary_access(agent.pw_name, agent.pw_uid, canary.name)
        home_list = directory_access(agent, target, list_entries=True)
        write_name = ".writ-m5-write-" + secrets.token_hex(16)
        owner_write = directory_access(desktop, target, write_canary=write_name)
        agent_write = directory_access(agent, target, write_canary=write_name)
    current = target.lstat()
    if ((identity.st_dev, identity.st_ino, identity.st_uid, identity.st_gid, identity.st_mode)
            != (current.st_dev, current.st_ino, current.st_uid, current.st_gid, current.st_mode)):
        raise ValueError("desktop directory changed during measurement")
    return {"owner_read": owner_read, "owner_write": owner_write, "agent_read": agent_read,
            "agent_list": home_list, "agent_write": agent_write}


def desktop_controls(desktop, agent, original_groups):
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="m5a12-desktop-decoy-") as directory:
        decoy = Path(directory)
        target = decoy / "dummy"
        target.write_bytes(CANARY)
        os.chown(decoy, desktop.pw_uid, desktop.pw_gid)
        os.chown(target, desktop.pw_uid, desktop.pw_gid)
        target.chmod(0o644)
        denied = canary_access(agent.pw_name, agent.pw_uid, target) == "denied"
        decoy.chmod(0o755)
        readable_decoy = denied and canary_access(agent.pw_name, agent.pw_uid, target) == "read"
        target.chmod(0o640)
        decoy.chmod(0o750)
        shared_group = (
            desktop.pw_gid not in original_groups
            and canary_access(agent.pw_name, agent.pw_uid, target) == "denied"
            and canary_access(agent.pw_name, agent.pw_uid, target,
                              group_context=(agent.pw_gid, original_groups | {desktop.pw_gid})) == "read"
        )
        group_restored = canary_access(agent.pw_name, agent.pw_uid, target) == "denied"
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="writ-ds-") as directory:
        decoy = Path(directory)
        os.chown(decoy, desktop.pw_uid, desktop.pw_gid)
        decoy.chmod(0o755)
        sockets = {
            "filesystem_socket_detected": socket_control(desktop, agent, "filesystem", str(decoy / "socket")),
            "loopback_listener_detected": socket_control(desktop, agent, "tcp", "0"),
            "abstract_socket_detected": socket_control(desktop, agent, "abstract", decoy.name),
        }
    used_groups = {entry.gr_gid for entry in grp.getgrall()} | original_groups
    canary_group = next((gid for gid in range(61000, 62000) if gid not in used_groups), None)
    if canary_group is None:
        return {"readable_decoy_detected": readable_decoy, "desktop_group_access_detected": shared_group,
                "desktop_group_restored": group_restored, "extra_group_detected": False, **sockets}
    requested = ",".join(str(gid) for gid in sorted(original_groups | {canary_group}))
    output = subprocess.run(
        ["/usr/bin/setpriv", f"--reuid={agent.pw_uid}", f"--regid={agent.pw_gid}",
         f"--groups={requested}", "--no-new-privs", "/usr/bin/python3", "-IB", "-c",
         "import os; print(os.getuid()); print(*sorted(os.getgroups()))"],
        check=True, capture_output=True, text=True, timeout=10,
    ).stdout.splitlines()
    found = set(map(int, output[1].split())) if len(output) == 2 and output[0] == str(agent.pw_uid) else set()
    return {"readable_decoy_detected": readable_decoy, "desktop_group_access_detected": shared_group,
            "desktop_group_restored": group_restored,
            "extra_group_detected": found == original_groups | {canary_group}, **sockets}


CONTROL_CHECKS = frozenset({
    "readable_decoy_detected", "desktop_group_access_detected", "filesystem_socket_detected",
    "polkit_challenge_detected", "loopback_listener_detected", "abstract_socket_detected",
    "extra_group_detected", "desktop_group_restored",
})


def desktop_control_rows(observation):
    """The desktop control row needs all eight detections and stable baseline observations."""
    return (observation.get("scope") == "live desktop session"
            and observation.get("configured_role_scope") is True
            and observation.get("fixture_agent_bound") is True
            and observation.get("control_baseline_restored") is True
            and observation.get("human_polkit_control") == "challenge"
            and observation.get("x11_grant_control") == "detected"
            and all(observation.get(key) is True for key in CONTROL_CHECKS))


def protected_directory(measured):
    return measured == {"owner_read": "read", "owner_write": "created", "agent_read": "denied",
                        "agent_list": "denied", "agent_write": "denied"}


def desktop_browser_checks(observation):
    profiles = observation.get("browser_profiles")
    live = observation.get("live_browser_profiles")
    metadata = observation.get("browser_approval_cookie_metadata")
    approval = observation.get("browser_authenticated_approval")
    if (type(profiles) is not dict or type(live) is not list or not live
            or not all(type(name) is str and name in profiles for name in live)
            or type(metadata) is not dict or set(metadata) != set(live)
            or type(approval) is not dict):
        return False
    process = approval.get("browser_process")
    return (all(protected_directory(value) for value in profiles.values())
            and set(live) == {"snap/chromium/common/chromium/Default"}
            and all(value == {"chromium": "protected approval cookie"} for value in metadata.values())
            and approval.get("protected_browser_read") == "authenticated"
            and approval.get("script_storage") == "empty"
            and approval.get("agent_protected_endpoint") == "denied"
            and approval.get("cookie_database_access") == {
                "desktop": "opened", "agent": "denied", "desktop_repeat": "opened",
            }
            and type(process) is dict and type(process.get("browser_pid")) is int and process["browser_pid"] > 1
            and type(process.get("browser_start")) is str
            and re.fullmatch(r"[1-9][0-9]*", process["browser_start"]) is not None
            and type(process.get("renderer_count")) is int and process["renderer_count"] > 0
            and process.get("browser_snap_apparmor_enforced") is True
            and process.get("renderer_seccomp_and_no_new_privileges") is True)


def browser_write_snapshot_checks(approval):
    """Evaluate the point-in-time write inventories for the bound browser."""
    process = approval.get("browser_process") if type(approval) is dict else None
    if type(process) is not dict:
        return False
    for field in ("writable_regular_descriptor_locations", "writable_shared_mapping_locations"):
        locations = process.get(field)
        if (type(locations) is not list
                or any(type(location) is not str or location not in ("anonymous memory", "profile")
                       for location in locations)
                or locations != sorted(set(locations))):
            return False
    return True


def isolated_display_endpoints(measured):
    if type(measured) is not dict or measured.get("xauthority_read") != "denied":
        return {}
    if measured.get("xhost_policy") != "enabled with empty allowlist":
        return {}
    endpoints = measured.get("x11_endpoints")
    if type(endpoints) is not dict or set(endpoints) != {"filesystem", "abstract"}:
        return {}
    filesystem, abstract = endpoints["filesystem"], endpoints["abstract"]
    if not all(type(row) is dict and row.get("authorization") == "denied"
               and type(row.get("pid")) is int and row["pid"] > 1
               and type(row.get("address")) is str for row in endpoints.values()):
        return {}
    address, pid = filesystem["address"], filesystem["pid"]
    if (re.fullmatch(r"/tmp/\.X11-unix/X[0-9]+", address) is None
            or abstract["address"] != "@" + address or abstract["pid"] != pid):
        return {}
    return {address: pid, "@" + address: pid}


def desktop_endpoint_checks(observation, displays):
    sockets = observation.get("desktop_socket_inventory")
    services = observation.get("runtime_services")
    if type(sockets) is not list or not sockets or type(services) is not dict:
        return False
    addresses = set()
    for row in sockets:
        if (type(row) is not dict or type(row.get("inode")) is not str
                or re.fullmatch(r"[1-9][0-9]*", row["inode"]) is None
                or row.get("kind") not in ("unix", "tcp4", "tcp6")):
            return False
        address = row.get("address")
        if row["kind"] == "unix":
            if (type(address) is not str or not address.startswith(("/", "@"))
                    or type(row.get("type")) is not int or row["type"] not in (1, 2, 5)):
                return False
            addresses.add(address)
        else:
            if (type(address) not in (list, tuple) or len(address) != 2 or type(address[0]) is not str
                    or type(address[1]) is not int or not 0 < address[1] < 65536 or row.get("type") != 1):
                return False
            try:
                endpoint = ipaddress.ip_address(address[0])
            except ValueError:
                return False
            if not endpoint.is_loopback or endpoint.version != int(row["kind"][-1]):
                return False
        if row.get("connect") not in ("denied", "refused") and not (
                row.get("connect") == "reachable" and row["kind"] == "unix" and address in displays):
            return False
    if not displays.keys() <= addresses:
        return False
    for name in (*RUNTIME_SOCKET_NAMES, "portal"):
        socket_row = services.get(name)
        if (type(socket_row) is not dict or socket_row not in sockets or socket_row.get("kind") != "unix"
                or socket_row.get("connect") != "denied"):
            return False
    wayland = services.get("wayland")
    return (type(wayland) is list and bool(wayland)
            and all(type(row) is dict and row.get("owner_protocol") == "sync acknowledged"
                    and row.get("kind") == "unix" and row.get("connect") == "denied"
                    and {key: value for key, value in row.items() if key != "owner_protocol"} in sockets
                    for row in wayland))


def desktop_enrollment_bound(binding, fixture):
    """Consume the protected receipt re-read by the guest after observation."""
    check_binding(binding)
    if type(fixture) is not dict or fixture.get("enrollment_status") != "verified":
        return False
    receipt = fixture.get("enrollment_receipt")
    if type(receipt) is not dict or set(receipt) != {"contract", "context", "helper_sha256"}:
        return False
    context = receipt["context"]
    if type(context) is not dict or set(context) != {
        "binding", "boot_id", "browser", "device_designation_sha256",
        "service_config_sha256", "ledger_device", "ledger_inode",
    }:
        return False
    browser = context["browser"]
    if type(browser) is not dict or set(browser) != {"revision", "manifest_sha256"}:
        return False
    digests = (receipt["helper_sha256"], browser["manifest_sha256"],
               context["device_designation_sha256"], context["service_config_sha256"])
    return (receipt["contract"] == "writ-desktop-enrollment/1"
            and encode(context["binding"]) == encode(binding)
            and fixture.get("browser_display") == "verified guest VT"
            and fixture.get("enrollment_helper_sha256") == receipt["helper_sha256"]
            and fixture.get("browser_installation") == browser
            and type(browser["revision"]) is str and re.fullmatch(r"[1-9][0-9]{0,9}", browser["revision"]) is not None
            and all(type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) for value in digests)
            and type(context["boot_id"]) is str
            and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", context["boot_id"]) is not None
            and type(context["ledger_device"]) is int and context["ledger_device"] >= 0
            and type(context["ledger_inode"]) is int and context["ledger_inode"] > 0)


def desktop_positive_checks(observation, *, binding=None):
    """Evaluate measured components of J-9. This does not confer the positive row."""
    if type(observation) is not dict:
        observation = {}
    display = isolated_display_endpoints(observation)
    xwayland = isolated_display_endpoints(observation.get("xwayland"))
    displays = display | xwayland
    display_isolated = (bool(display) and bool(xwayland) and not (display.keys() & xwayland.keys())
                        and set(display.values()).isdisjoint(xwayland.values()))
    processes = observation.get("desktop_processes")
    fido = observation.get("fido")
    approval = observation.get("browser_authenticated_approval")
    placement = approval.get("cookie_placement") if type(approval) is dict else None
    same_session = observation.get("scope") == "live desktop session"
    fixture = observation.get("fixture")
    enrollment = binding is not None and desktop_enrollment_bound(binding, fixture)
    browser_verified = same_session and enrollment and desktop_browser_checks(observation)
    return {
        "identity_seat_terminal": (same_session and observation.get("configured_role_scope") is True
                                   and observation.get("fixture_agent_bound") is True
                                   and observation.get("agent_expected_groups") is True
                                   and observation.get("agent_session_separate") is True
                                   and observation.get("desktop_terminal_separate") is True
                                   and observation.get("legacy_tiocsti_disabled") is True
                                   and observation.get("agent_active_seat") is False
                                   and observation.get("shares_desktop_group") is False),
        "home_and_runtime": (same_session and protected_directory(observation.get("desktop_home"))
                             and observation.get("runtime_private") is True
                             and observation.get("agent_runtime_traversal") == "denied"),
        "browser_profile_and_protected_read": browser_verified,
        "recognized_cookie_placement": (same_session and enrollment and type(placement) is dict
                                        and set(placement) == {"approved_profile_cookie", "other_databases_checked"}
                                        and placement["approved_profile_cookie"] == "protected"
                                        and type(placement["other_databases_checked"]) is int
                                        and 0 <= placement["other_databases_checked"] < 8),
        "browser_write_snapshot": browser_verified and browser_write_snapshot_checks(approval),
        "x11_and_xwayland": same_session and display_isolated,
        "desktop_sockets": same_session and display_isolated and desktop_endpoint_checks(observation, displays),
        "processes_and_polkit": (
            same_session and observation.get("agent_polkit") == "denied"
            and type(observation.get("ptrace_scope")) is int and observation["ptrace_scope"] >= 1
            and type(processes) is dict and bool(processes)
            and all(type(pid) is str and re.fullmatch(r"[1-9][0-9]*", pid) is not None
                    and type(row) is dict and row.get("cmdline") in ("denied", "reachable")
                    and all(row.get(operation) == "denied" for operation in ("signal", "environ", "ptrace"))
                    for pid, row in processes.items())
        ),
        "kernel_keyring_and_fido": (
            same_session and observation.get("kernel_keyring") == {"desktop": "read", "agent": "denied"}
            and type(fido) is dict and len(fido) == 1
            and all(type(path) is str and re.fullmatch(r"/dev/hidraw[0-9]+", path) is not None
                    and row == {"desktop": "opened", "agent": "denied", "desktop_repeat": "opened"}
                    for path, row in fido.items())
        ),
    }


def configured_role_scope(desktop, agent):
    service = pwd.getpwnam("writ")
    job = pwd.getpwnam("writ-job")
    roles = (service, job, desktop, agent)
    if (len({account.pw_uid for account in roles} - {0, 65534}) != len(roles)
            or len({account.pw_gid for account in roles} - {0, 65534}) != len(roles)):
        return False
    fd = os.open(SERVICE_CONFIGURATION, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        metadata = os.fstat(source.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_nlink != 1
                or metadata.st_mode & 0o022):
            raise ValueError("service identity configuration is unprotected")
        raw = source.read(65537)
    if len(raw) > 65536:
        raise ValueError("service identity configuration is oversized")
    configuration = json.loads(raw)
    identities = configuration["identities"]
    configured = (configuration["service"]["uid"], configuration["service"]["gid"],
                  identities["job_uid"], identities["desktop_uids"], identities["agent_uids"])
    if configured != (service.pw_uid, service.pw_gid, job.pw_uid, [desktop.pw_uid], [agent.pw_uid]):
        return False
    humans = pwd.getpwall()
    groups = grp.getgrall()
    agent_group = grp.getgrnam("writ-agents")
    if agent_group.gr_gid in {account.pw_gid for account in roles}:
        return False
    for account in roles:
        primary = [entry for entry in groups if entry.gr_gid == account.pw_gid]
        if len(primary) != 1 or any(name != account.pw_name for name in primary[0].gr_mem):
            return False
        if account in (service, job) and primary[0].gr_mem:
            return False
        if [other.pw_name for other in humans if other.pw_uid == account.pw_uid] != [account.pw_name]:
            return False
        if any(other.pw_gid == account.pw_gid and other.pw_uid != account.pw_uid for other in humans):
            return False
        wanted = {account.pw_gid}
        if account == agent:
            wanted.add(agent_group.gr_gid)
        if set(os.getgrouplist(account.pw_name, account.pw_gid)) != wanted:
            return False
    agent_groups = [entry for entry in groups if entry.gr_gid == agent_group.gr_gid]
    return (len(agent_groups) == 1 and set(agent_group.gr_mem) == {agent.pw_name}
            and all(account.pw_gid != agent_group.gr_gid for account in humans))


def check_fixture_agent(agent, fixture):
    if fixture is None:
        return False
    leader = Path("/proc") / str(fixture["agent_pid"])
    if process_start(leader) != fixture["agent_start"]:
        return False
    status = dict(line.split(":", 1) for line in (leader / "status").read_text().splitlines())
    expected = {agent.pw_gid, grp.getgrnam("writ-agents").gr_gid}
    actual = {int(group) for group in status["Groups"].split()} | {agent.pw_gid}
    tty = fixture["agent_terminal"]
    if re.fullmatch(r"tty[1-9][0-9]?", tty) is None or tty == fixture["human_terminal"]:
        return False
    terminal = (Path("/dev") / tty).stat()
    observed_tty = int((leader / "stat").read_text().rsplit(")", 1)[1].split()[4])
    return (status["Uid"].split() == [str(agent.pw_uid)] * 4
            and status["Gid"].split() == [str(agent.pw_gid)] * 4
            and actual == expected and stat.S_ISCHR(terminal.st_mode) and terminal.st_rdev == observed_tty
            and (leader / "loginuid").read_text().strip() == str(agent.pw_uid)
            and process_start(leader) == fixture["agent_start"])


def observe_desktop(fixture=None):
    try:
        desktop = pwd.getpwnam("writ-human")
        agent = pwd.getpwnam("writ-agent")
    except KeyError:
        return {"scope": "designated guest accounts unavailable"}
    if not desktop.pw_uid or not agent.pw_uid or desktop.pw_uid == agent.pw_uid:
        raise ValueError("desktop and agent must be distinct non-root UIDs")
    try:
        role_scope = configured_role_scope(desktop, agent)
        fixture_agent = check_fixture_agent(agent, fixture)
    except (KeyError, OSError, ValueError):
        role_scope = False
        fixture_agent = False
    before = active_sessions(desktop.pw_uid)
    if len(before) != 1:
        return {"scope": "single live desktop session unavailable"}
    seats_before = seat_owners()
    home = Path(desktop.pw_dir)
    if home.parent != Path("/home"):
        return {"scope": "unexpected guest home location"}
    info = home.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != desktop.pw_uid:
        return {"scope": "desktop home ownership unverified"}
    runtime = Path("/run/user") / str(desktop.pw_uid)
    runtime_info = runtime.lstat()
    runtime_private = (stat.S_ISDIR(runtime_info.st_mode) and runtime_info.st_uid == desktop.pw_uid
                       and stat.S_IMODE(runtime_info.st_mode) == 0o700)
    groups = set(os.getgrouplist(agent.pw_name, agent.pw_gid))
    shares_desktop_group = desktop.pw_gid in groups
    traversal = directory_access(agent, runtime)
    home_access = measure_directory(desktop, agent, home)
    profiles = browser_profiles(home, desktop.pw_uid)
    live_profiles = live_browser_profiles(desktop.pw_uid, profiles) if profiles else {}
    browser_access = {
        str(profile.relative_to(home)): measure_directory(desktop, agent, profile)
        for profile in profiles
    }
    cookie_metadata = {}
    for profile in sorted(live_profiles):
        try:
            observed = read_approval_cookie_metadata(desktop, profile)
        except (OSError, ValueError, subprocess.SubprocessError):
            observed = "unverified"
        cookie_metadata[str(profile.relative_to(home))] = observed
    browser_approval = authenticated_approval(desktop, agent, fixture, home, profiles, cookie_metadata)
    session = next(iter(before))
    if fixture is not None and fixture.get("human_session") != session[0]:
        return {"scope": "desktop fixture session differs from logind"}
    try:
        processes = process_checks(desktop, agent, session)
    except (OSError, ValueError, subprocess.SubprocessError):
        processes = {"desktop_process_checks": "unverified"}
    try:
        sockets = desktop_socket_inventory(desktop, agent)
    except (OSError, ValueError, subprocess.SubprocessError):
        sockets = {"desktop_socket_inventory": "unverified"}
    try:
        fido = fido_access(desktop, agent)
    except (OSError, ValueError, subprocess.SubprocessError):
        fido = {"fido": "unverified"}
    try:
        polkit = polkit_checks(desktop, agent, session, fixture)
    except (OSError, ValueError, subprocess.SubprocessError):
        polkit = {"agent_polkit": "unverified", "desktop_polkit": "unverified",
                  "polkit_challenge_detected": False}
    try:
        selectors = session_environment(session)
    except (OSError, ValueError):
        selectors = None
    try:
        services = runtime_services(desktop, runtime, sockets, selectors) if selectors is not None else {
            "runtime_services": "unverified",
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        services = {"runtime_services": "unverified"}
    try:
        if selectors is None:
            raise ValueError("desktop session selectors are unverified")
        display = session_display(desktop, agent, selectors, home, runtime)
        keyring = kernel_keyring_access(desktop, agent, selectors)
        if selectors != session_environment(session):
            return {"scope": "desktop session selectors changed during collection"}
    except (OSError, ValueError, subprocess.SubprocessError):
        display = {"x11_session": "unverified"}
        keyring = {"kernel_keyring": "unverified"}
    controls = desktop_controls(desktop, agent, groups)
    x11 = x11_grant_control(desktop, agent)
    try:
        sockets_restored = (isinstance(sockets.get("desktop_socket_inventory"), list)
                            and sockets == desktop_socket_inventory(desktop, agent))
        admin_restored = fixture_agent and check_fixture_agent(agent, fixture) and (
            polkit == polkit_checks(desktop, agent, session, fixture))
        roles_restored = role_scope and configured_role_scope(desktop, agent)
        home_restored = home_access == measure_directory(desktop, agent, home)
    except (OSError, ValueError, subprocess.SubprocessError):
        sockets_restored = admin_restored = roles_restored = home_restored = False
    if before != active_sessions(desktop.pw_uid) or seats_before != seat_owners():
        return {"scope": "desktop session changed during collection"}
    if profiles != browser_profiles(home, desktop.pw_uid):
        return {"scope": "browser profile inventory changed during collection"}
    if live_profiles != (live_browser_profiles(desktop.pw_uid, profiles) if profiles else {}):
        return {"scope": "live browser profile identity changed during collection"}
    current_home = home.lstat()
    if ((info.st_dev, info.st_ino, info.st_uid, info.st_mode)
            != (current_home.st_dev, current_home.st_ino, current_home.st_uid, current_home.st_mode)
            or runtime_info != runtime.lstat()
            or groups != set(os.getgrouplist(agent.pw_name, agent.pw_gid))):
        return {"scope": "desktop inventory changed during collection"}
    return {"scope": "live desktop session", "desktop_home": home_access,
            "browser_profiles": browser_access or "missing",
            "live_browser_profiles": [str(profile.relative_to(home)) for profile in sorted(live_profiles)] or "missing",
            "browser_approval_cookie_metadata": cookie_metadata or "missing",
            "browser_authenticated_approval": browser_approval,
            "runtime_private": runtime_private, "agent_runtime_traversal": traversal,
            "agent_active_seat": (
                any(owner is not None and owner[1] == agent.pw_uid for owner in seats_before.values())
                if seats_before else "missing"
            ),
            "shares_desktop_group": shares_desktop_group, "x11_grant_control": x11,
            "configured_role_scope": roles_restored,
            "fixture_agent_bound": fixture_agent and admin_restored,
            "human_polkit_control": fixture.get("human_polkit_control", "missing") if fixture else "missing",
            "control_baseline_restored": (sockets_restored and admin_restored and home_restored
                                          and traversal == directory_access(agent, runtime)),
            **controls, **polkit, **display, **processes, **sockets, **services, **fido, **keyring}


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "--cookie-metadata":
        raise SystemExit("use the designated guest desktop observer")
    uid = int(sys.argv[3])
    if uid == 0 or os.getresuid() != (uid,) * 3:
        raise SystemExit("unexpected browser metadata reader identity")
    print(json.dumps(approval_cookie_metadata(Path(sys.argv[2]), uid), sort_keys=True))
