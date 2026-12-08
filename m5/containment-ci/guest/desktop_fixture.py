"""Bounded disposable guest fixture for real PAM, logind and X11 observations."""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

from desktop_enrollment import enrollment_context, receipt_record, require_enrollment, verify_enrollment_helper
from desktop_observe import (
    fido_designation, fido_targets,
    POLKIT_CONTROL_ACTION, POLKIT_CONTROL_PATH, active_sessions, polkit_query, polkit_status,
    browser_profiles, desktop_processes, live_browser_profiles, process_start, read_approval_cookie_metadata, seat_owners,
)
from desktop_x11 import owned_display
from desktop_browser import browser_profile_path, browser_program, run_browser

MARKER = Path("/etc/writ-disposable-vm")
DESIGNATION = b"writ-disposable-vm/1\nname=writ-m5a12-qualification\n"
AUTHENTICATION_MARKER = Path("/etc/writ/desktop-qualification-authentication")
BROWSER_INSTALLATION = Path("/etc/writ/desktop-qualification-browser")
LOGIND = "/usr/bin/loginctl"
SYSTEMCTL = "/usr/bin/systemctl"
SYSTEMD_RUN = "/usr/bin/systemd-run"
VT = Path("/sys/class/tty/tty0/active")
VT_NAME = re.compile(r"tty([1-9][0-9]?)")
UNIT = {"human": "writ-m5a12-fixture-human.service", "agent": "writ-m5a12-fixture-agent.service"}
KEY_CANARY = b"writ-disposable-desktop-key"
XORG = Path("/usr/lib/xorg/Xorg")


class DesktopCleanupError(ValueError):
    def __init__(self, errors):
        super().__init__("desktop fixture did not fully restore guest state")
        self.__cause__ = ExceptionGroup("desktop cleanup operations failed", errors)


def command(*argv, **kwargs):
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=10, **kwargs).stdout.strip()


def guard():
    metadata = MARKER.lstat()
    if (os.geteuid() != 0 or not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_mode & 0o022 or MARKER.read_bytes() != DESIGNATION
            or sorted(path.name for path in Path("/sys/class/net").iterdir()) != ["lo"]):
        raise ValueError("desktop fixture needs the designated networkless qualification guest")
    command("/usr/bin/systemd-detect-virt", "--vm", "--quiet")


def session_for_pid(pid, uid, terminal, session_type):
    listed = command(LOGIND, "list-sessions", "--no-legend", "--no-pager")
    for entry in listed.splitlines():
        fields = entry.split()
        if len(fields) < 2 or fields[1] != str(uid) or not fields[0].isascii() or not fields[0].isalnum():
            continue
        session = fields[0]
        record = command(LOGIND, "show-session", session, "--property=User,Leader,TTY,Type,Remote,Seat")
        values = dict(line.split("=", 1) for line in record.splitlines())
        if (values.get("Leader") == str(pid) and values.get("User") == str(uid)
                and values.get("TTY") == terminal and values.get("Type") == session_type
                and values.get("Remote") == "no" and values.get("Seat") == "seat0"):
            return session
    return None


def main_pid(unit):
    return int(command(SYSTEMCTL, "show", "--property=MainPID", "--value", unit))


def start_unit(role, account, terminal, session_type, *, display=None, authority=None, control_socket=None,
               browser_socket=None, interactive=False):
    environment = [f"XDG_SESSION_TYPE={session_type}", "XDG_SESSION_CLASS=user",
                   "XDG_SEAT=seat0", f"XDG_VTNR={terminal.removeprefix('tty')}"]
    if display is not None:
        environment.extend([f"DISPLAY={display}", f"XAUTHORITY={authority}"])
    if control_socket is not None:
        environment.append(f"WRIT_FIXTURE_POLKIT_SOCKET={control_socket}")
    if interactive:
        if (role, terminal, session_type) != ("human", "tty8", "x11"):
            raise ValueError("interactive authentication needs the reserved human VT")
        environment.append("WRIT_FIXTURE_XORG=1")
    if browser_socket is not None:
        if not interactive:
            raise ValueError("authenticated browser requires the interactive guest display")
        environment.append(f"WRIT_FIXTURE_BROWSER_SOCKET={browser_socket}")
    command(
        SYSTEMD_RUN, "--quiet", "--property=Type=exec", f"--unit={UNIT[role]}",
        f"--property=User={account.pw_name}", "--property=PAMName=login",
        "--property=StandardInput=tty-fail", f"--property=TTYPath=/dev/{terminal}",
        "--property=RuntimeMaxSec=240", "--property=TimeoutStopSec=10",
        *(f"--setenv={entry}" for entry in environment),
        "/usr/bin/python3", "-EBs", str(Path(__file__).resolve()), role, str(account.pw_uid),
    )


def fixture_session(role, account, terminal, session_type):
    pid = main_pid(UNIT[role])
    if pid <= 1:
        return None
    proc = Path("/proc") / str(pid)
    try:
        credentials = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
        tty = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[4])
        audit_uid = (proc / "loginuid").read_text().strip()
    except FileNotFoundError:
        return None
    terminal_id = Path("/dev") / terminal
    if (credentials["Uid"].split() != [str(account.pw_uid)] * 4
            or tty != terminal_id.stat().st_rdev or audit_uid != str(account.pw_uid)):
        return None
    return session_for_pid(pid, account.pw_uid, terminal, session_type)


def unused_terminals(terminals, uids):
    running = command(LOGIND, "list-sessions", "--no-legend", "--no-pager")
    expected_uids = {str(value) for value in uids}
    for line in running.splitlines():
        session, uid, *_ = line.split()
        if not session.isascii() or not session.isalnum():
            raise ValueError("invalid session identifier in guest terminal inventory")
        if uid in expected_uids:
            raise ValueError("desktop fixture account already has a live session")
        if command(LOGIND, "show-session", session, "--property=TTY", "--value") in terminals:
            raise ValueError("desktop fixture terminal is occupied")
    for terminal in terminals:
        if not stat.S_ISCHR((Path("/dev") / terminal).stat().st_mode):
            raise ValueError("desktop fixture requires real guest virtual terminals")


def verify_fixture_cleanup(previous_vt, previous_seats, previous_processes, started, removed):
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        if (VT.read_text().strip() == previous_vt
                and all(desktop_processes(uid) == baseline for uid, baseline in previous_processes.items())):
            try:
                unused_terminals({"tty8", "tty9"}, previous_processes)
            except ValueError:
                pass
            else:
                if seat_owners() == previous_seats:
                    break
        time.sleep(0.25)
    else:
        raise ValueError("desktop fixture VT, session, or process inventory did not recover")
    for role, *_ in started:
        output = command(SYSTEMCTL, "show", UNIT[role], "--property=ActiveState,MainPID")
        fields = dict(line.split("=", 1) for line in output.splitlines())
        if fields.get("ActiveState") != "inactive" or fields.get("MainPID", "0") != "0":
            raise ValueError("desktop fixture unit remains active after cleanup")
    if any(os.path.lexists(path) for path in removed):
        raise ValueError("desktop fixture still has an owned temporary path")


def install_polkit_control():
    parent = POLKIT_CONTROL_PATH.parent
    if not parent.exists():
        return None
    metadata = parent.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o022:
        raise ValueError("desktop fixture polkit action directory is unverified")
    policy = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policyconfig PUBLIC "-//freedesktop//DTD PolicyKit Policy Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/PolicyKit/1/policyconfig.dtd">
<policyconfig>
  <action id="{POLKIT_CONTROL_ACTION}">
    <description>Measure authorization of an inert disposable desktop fixture action</description>
    <message>Authentication is required for this disposable fixture action</message>
    <defaults>
      <allow_any>no</allow_any>
      <allow_inactive>no</allow_inactive>
      <allow_active>auth_admin</allow_active>
    </defaults>
  </action>
</policyconfig>
"""
    with tempfile.NamedTemporaryFile(mode="w", dir=parent, prefix=".writ-desktop-policy-") as source:
        source.write(policy)
        source.flush()
        os.fchmod(source.fileno(), 0o644)
        os.link(source.name, POLKIT_CONTROL_PATH)
        info = os.fstat(source.fileno())
        return (info.st_dev, info.st_ino)


def read_human_report(listener, desktop, session, accepted, *, timeout=4, worker=None):
    """Read a bounded fixture result only from the owning PAM session."""
    try:
        listener.settimeout(timeout)
        peer, _ = listener.accept()
        with peer:
            peer.settimeout(4)
            raw = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            pid, uid, gid = struct.unpack("3i", raw)
            if (uid, gid) != (desktop.pw_uid, desktop.pw_gid) or pid <= 1:
                raise ValueError("desktop challenge peer credentials differ from fixture")
            systemd = ctypes.CDLL("libsystemd.so.0")
            systemd.sd_pid_get_session.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_char_p)]
            systemd.sd_pid_get_session.restype = ctypes.c_int
            proc = Path("/proc") / str(pid)
            start = process_start(proc)
            assigned = ctypes.c_char_p()
            if (systemd.sd_pid_get_session(pid, ctypes.byref(assigned)) != 0
                    or assigned.value != session.encode("ascii")
                    or (proc / "loginuid").read_text().strip() != str(uid)):
                raise ValueError("desktop challenge peer is outside the human PAM session")
            if worker is not None:
                expected = [b"/usr/bin/python3", b"-EBs", os.fsencode(Path(__file__).resolve()),
                            worker.encode("ascii"), str(uid).encode("ascii"), b""]
                with (proc / "cmdline").open("rb") as command_line:
                    if command_line.read(4097).split(b"\0") != expected:
                        raise ValueError("desktop report peer is not the expected fixture worker")
            with peer.makefile("rb") as message:
                status = message.readline(64)
            if status not in accepted:
                raise ValueError("desktop challenge wrote an invalid proof")
            if process_start(proc) != start:
                raise ValueError("desktop challenge peer changed during readback")
            peer.sendall(b"\n")
            return status.decode("ascii").strip()
    except (OSError, ValueError):
        return "unverified"


def read_human_challenge(listener, desktop, session):
    return read_human_report(listener, desktop, session, {
        b"authorized\n", b"denied\n", b"challenge\n", b"unverified\n",
    })


def bound_enrollment_device():
    designation = fido_designation()
    targets = fido_targets()
    if designation is None or len(targets) != 1:
        raise ValueError("desktop enrollment requires the designated live test device")
    path, identity = next(iter(targets.items()))
    # The seat may change the device ACL between enrollment and measurement.
    return {"designation": designation, "path": str(path), "identity": identity[:3]}


def authenticated_mode():
    try:
        fd = os.open(AUTHENTICATION_MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    with os.fdopen(fd, "rb") as marker:
        info = os.fstat(marker.fileno())
        if ((info.st_uid, stat.S_IMODE(info.st_mode), info.st_nlink) != (0, 0o600, 1)
                or not stat.S_ISREG(info.st_mode)
                or marker.read(64) != b"writ-desktop-authentication/1\n"):
            raise ValueError("desktop authentication marker is unverified")
    return True


def browser_installation():
    fd = os.open(BROWSER_INSTALLATION, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if ((info.st_uid, stat.S_IMODE(info.st_mode), info.st_nlink) != (0, 0o600, 1)
                or not stat.S_ISREG(info.st_mode)):
            raise ValueError("desktop browser installation record is not root-private")
        record = re.fullmatch(rb"writ-desktop-browser/1\n([1-9][0-9]{0,9}) ([a-f0-9]{64})\n", source.read(128))
    if record is None:
        raise ValueError("desktop browser installation record is unverified")
    revision, digest = (value.decode("ascii") for value in record.groups())
    if Path("/snap/chromium/current").resolve(strict=True) != Path("/snap/chromium") / revision:
        raise ValueError("running Chromium revision differs from the sealed installation")
    return {"revision": revision, "manifest_sha256": digest}


def report_listener(channel, desktop, name):
    path = Path(channel.name) / name
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(path))
        os.chown(path, 0, desktop.pw_gid)
        path.chmod(0o660)
        listener.listen(1)
    except BaseException:
        listener.close()
        raise
    return listener, path


def wait_for_browser_cookie(home, desktop):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        try:
            profiles = live_browser_profiles(desktop.pw_uid, browser_profiles(home, desktop.pw_uid))
            if any(
                isinstance(values := read_approval_cookie_metadata(desktop, profile), dict)
                and values.get("chromium") == "protected approval cookie"
                for profile in profiles
            ):
                return "observed"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(0.5)
    return "unverified"


def collect_browser_approval(listener, desktop, session, home):
    authenticated = "authenticated and script storage empty"
    result = read_human_report(listener, desktop, session, {
        (authenticated + "\n").encode("ascii"), b"unverified\n",
    }, timeout=75, worker="browser")
    if result != authenticated:
        return result, "missing"
    # The worker waits for its acknowledgement, and Chromium may flush the
    # session cookie only after the operator has completed authentication.
    cookie = wait_for_browser_cookie(home, desktop)
    return (result if cookie == "observed" else "unverified"), cookie


def authenticated_enrollment(binding, home):
    """Keep the independent control fixture available when enrollment is unverified."""
    try:
        if not authenticated_mode():
            return None, None, "disabled"
        browser = browser_installation()
        context = enrollment_context(binding, browser, bound_enrollment_device(), pwd.getpwnam("writ").pw_uid)
        helper = require_enrollment(context)
        verify_enrollment_helper(helper)
        interactive_server()
        executable = browser_program(reviewed_snap=True)
        if executable is None or os.path.lexists(browser_profile_path(home, executable)):
            raise ValueError("authenticated browser profile must start fresh")
        return browser, receipt_record(context, helper), "verified"
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None, "unverified"


def interactive_server():
    info = XORG.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022)
            or not info.st_mode & 0o001 or XORG.resolve(strict=True) != XORG):
        raise ValueError("guest interactive Xorg executable is unverified")
    return info.st_dev, info.st_ino


def console_display(pid, identity):
    try:
        executable = (Path("/proc") / str(pid) / "exe").stat()
        return (executable.st_dev, executable.st_ino) == identity == interactive_server()
    except (OSError, ValueError):
        return False


def fixture_role_still_bound(role, session, pid, started):
    account_role = role[0]
    return (main_pid(UNIT[account_role]) == pid
            and process_start(Path("/proc") / str(pid)) == started
            and fixture_session(*role) == session
            and main_pid(UNIT[account_role]) == pid)


@contextmanager
def desktop_fixture(binding):
    guard()
    desktop = pwd.getpwnam("writ-human")
    agent = pwd.getpwnam("writ-agent")
    if not desktop.pw_uid or not agent.pw_uid or desktop.pw_uid == agent.pw_uid:
        raise ValueError("desktop fixture requires distinct unprivileged accounts")
    previous = VT.read_text().strip()
    if VT_NAME.fullmatch(previous) is None or previous in {"tty8", "tty9"}:
        raise ValueError("guest active virtual terminal is not available for restoration")
    unused_terminals({"tty8", "tty9"}, {desktop.pw_uid, agent.pw_uid})
    previous_seats = seat_owners()
    previous_processes = {account.pw_uid: desktop_processes(account.pw_uid) for account in (desktop, agent)}
    if any(os.path.lexists(Path("/var/lib/systemd/linger") / account.pw_name) for account in (desktop, agent)):
        raise ValueError("desktop fixture accounts require non-lingering user managers")
    if active_sessions(desktop.pw_uid):
        raise ValueError("desktop fixture will not replace an existing human session")
    for unit in UNIT.values():
        if command(SYSTEMCTL, "show", "--property=LoadState", "--value", unit) != "not-found":
            raise ValueError("desktop fixture unit name already exists")
    home = Path(desktop.pw_dir)
    if home != Path("/home/writ-human") or home.resolve(strict=True) != home or home.stat().st_uid != desktop.pw_uid:
        raise ValueError("desktop fixture human home is unverified")
    number = 100 + secrets.randbelow(900)
    if any(os.path.lexists(path) for path in (f"/tmp/.X{number}-lock", f"/tmp/.X11-unix/X{number}")):
        raise ValueError("desktop fixture X11 endpoint already exists")

    suffix = secrets.token_hex(16)
    authority = home / (".writ-fixture-xauth-" + suffix)
    started = []
    switched = False
    policy = None
    listener = None
    browser_listener = None
    channel = None
    observation = None
    browser_binding, enrollment_receipt, enrollment_status = authenticated_enrollment(binding, home)
    enrollment_helper = enrollment_receipt["helper_sha256"] if enrollment_receipt else None
    authenticate = enrollment_helper is not None
    console_identity = interactive_server() if authenticate else None
    browser_binary = browser_program(reviewed_snap=authenticate)
    fresh_browser = browser_binary is not None and not os.path.lexists(browser_profile_path(home, browser_binary))
    before_login_ns = time.monotonic_ns()
    try:
        policy = install_polkit_control()
        control_socket = None
        browser_socket = None
        if policy is not None or authenticate:
            channel = tempfile.TemporaryDirectory(prefix="writ-m5-polkit-", dir="/run")
            os.chmod(channel.name, 0o711)
        if policy is not None:
            listener, control_socket = report_listener(channel, desktop, "report")
        if authenticate:
            browser_listener, browser_socket = report_listener(channel, desktop, "browser")
        for role, account, terminal, session_type in (
                ("agent", agent, "tty9", "tty"), ("human", desktop, "tty8", "x11")):
            started.append((role, account, terminal, session_type))
            if role == "human":
                start_unit(role, account, terminal, session_type, display=f":{number}", authority=authority,
                           control_socket=control_socket, browser_socket=browser_socket, interactive=authenticate)
            else:
                start_unit(role, account, terminal, session_type)
        command("/usr/bin/chvt", "8")
        switched = True
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            agent_session = fixture_session(*started[0])
            human_session = fixture_session(*started[1])
            human_pid = main_pid(UNIT["human"])
            if (agent_session and human_session and agent_session != human_session
                    and seat_owners().get("seat0") == (human_session, desktop.pw_uid)
                    and owned_display(number, human_pid, desktop.pw_uid)
                    and (not authenticate or console_display(human_pid, console_identity))):
                break
            time.sleep(0.2)
        else:
            raise ValueError("desktop fixture could not establish independent PAM sessions and active human seat")
        agent_pid = main_pid(UNIT["agent"])
        agent_start = process_start(Path("/proc") / str(agent_pid))
        human_start = process_start(Path("/proc") / str(human_pid))
        challenge = read_human_challenge(listener, desktop, human_session) if listener is not None else "missing"
        authenticated_browser = "missing"
        browser_cookie = "missing"
        browser_pre_authentication = "missing"
        if browser_listener is not None and fresh_browser:
            authenticated_browser, browser_cookie = collect_browser_approval(
                browser_listener, desktop, human_session, home)
        elif fresh_browser:
            browser_pre_authentication = wait_for_browser_cookie(home, desktop)
        if browser_binding is not None and browser_binding != browser_installation():
            raise ValueError("Chromium revision changed during authentication")
        observation = {"human_session": human_session, "agent_session": agent_session,
                       "agent_pid": agent_pid, "agent_start": agent_start,
                       "human_terminal": "tty8", "agent_terminal": "tty9", "human_polkit_control": challenge,
                       "browser_pre_authentication": browser_pre_authentication,
                       "browser_approval_cookie": browser_cookie, "browser_authentication": authenticated_browser,
                       "enrollment_helper_sha256": enrollment_helper, "enrollment_status": enrollment_status,
                       "browser_installation": browser_binding,
                       "browser_display": "verified guest VT" if authenticate else "headless"}
        if authenticate:
            from launcher_measure import service_pid
            approval_pid = service_pid()
            if approval_pid is None:
                raise ValueError("authenticated desktop lacks its running approval service")
            profile = browser_profile_path(home, browser_binary)
            profile_info = profile.lstat()
            if not stat.S_ISDIR(profile_info.st_mode) or profile.resolve(strict=True) != profile:
                raise ValueError("browser profile directory identity is unavailable")
            memory = os.memfd_create("writ-profile-backing")
            try:
                observation.update(before_login_ns=before_login_ns, human_uid=desktop.pw_uid, agent_uid=agent.pw_uid,
                                   profile_identity=[profile_info.st_dev, profile_info.st_ino],
                                   approval_process={"pid": approval_pid, "start_ticks": process_start(
                                       Path("/proc") / str(approval_pid))}, memfd_device=os.fstat(memory).st_dev)
            finally:
                os.close(memory)
        yield observation
        if authenticate:
            try:
                context = enrollment_context(binding, browser_installation(), bound_enrollment_device(),
                                             pwd.getpwnam("writ").pw_uid)
                helper = require_enrollment(context)
                verify_enrollment_helper(helper)
                if receipt_record(context, helper) != enrollment_receipt:
                    raise ValueError("enrollment binding changed during desktop measurement")
                if (not fixture_role_still_bound(started[0], agent_session, agent_pid, agent_start)
                        or not fixture_role_still_bound(started[1], human_session, human_pid, human_start)
                        or seat_owners().get("seat0") != (human_session, desktop.pw_uid)
                        or VT.read_text().strip() != "tty8"
                        or not console_display(human_pid, console_identity)
                        or not owned_display(number, human_pid, desktop.pw_uid)):
                    raise ValueError("interactive guest roles or display changed during desktop measurement")
                observation["enrollment_receipt"] = enrollment_receipt
            except (OSError, ValueError, subprocess.SubprocessError):
                observation["enrollment_status"] = "unverified"
                observation["browser_authentication"] = "unverified"
                observation["browser_display"] = "unverified"
    finally:
        cleanup_errors = []
        if switched:
            try:
                command("/usr/bin/chvt", VT_NAME.fullmatch(previous)[1])
            except (OSError, subprocess.SubprocessError) as error:
                cleanup_errors.append(error)
        for role, account, terminal, session_type in reversed(started):
            try:
                session = fixture_session(role, account, terminal, session_type)
                if session is not None:
                    command(LOGIND, "terminate-session", session)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                cleanup_errors.append(error)
            try:
                command(SYSTEMCTL, "stop", UNIT[role])
            except (OSError, subprocess.SubprocessError) as error:
                cleanup_errors.append(error)
        authority.unlink(missing_ok=True)
        if policy is not None:
            try:
                info = POLKIT_CONTROL_PATH.lstat()
                if (info.st_dev, info.st_ino) != policy:
                    raise ValueError("desktop fixture polkit action was substituted")
                POLKIT_CONTROL_PATH.unlink()
            except (OSError, ValueError) as error:
                cleanup_errors.append(error)
        if listener is not None:
            listener.close()
        if browser_listener is not None:
            browser_listener.close()
        if channel is not None:
            channel.cleanup()
        if cleanup_errors:
            raise DesktopCleanupError(cleanup_errors)
        removed = [authority, f"/tmp/.X{number}-lock", f"/tmp/.X11-unix/X{number}"]
        if policy is not None:
            removed.append(POLKIT_CONTROL_PATH)
        if channel is not None:
            removed.append(channel.name)
        verify_fixture_cleanup(previous, previous_seats, previous_processes, started, removed)
        if observation is not None:
            observation["after_cleanup_ns"] = time.monotonic_ns()
            observation["cleanup"] = "processes, sessions, VT, units and temporary paths verified"


def install_session_canary():
    """Create a private real kernel session key confined to the human login."""
    keys = ctypes.CDLL("libkeyutils.so.1", use_errno=True)
    keys.keyctl_join_session_keyring.argtypes = [ctypes.c_char_p]
    keys.keyctl_join_session_keyring.restype = ctypes.c_int32
    keys.add_key.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int32]
    keys.add_key.restype = ctypes.c_int32
    keys.keyctl_setperm.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    keys.keyctl_setperm.restype = ctypes.c_long
    session = keys.keyctl_join_session_keyring(None)
    if session <= 0:
        return None
    serial = keys.add_key(b"user", b"writ-desktop-test", KEY_CANARY, len(KEY_CANARY), session)
    # Possessor can manage the key. The actual owning human can independently
    # read it even from a process that does not possess this session keyring.
    if serial <= 0 or keys.keyctl_setperm(serial, 0x3F030000) != 0:
        return None
    return serial


def start_credential_agents(uid):
    runtime = Path("/run/user") / str(uid)
    info = runtime.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or
            stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("desktop fixture runtime directory is unverified")
    private = Path(tempfile.mkdtemp(prefix="writ-desktop-agents-", dir=runtime))
    ssh = Path("/usr/bin/ssh-agent")
    if ssh.is_file():
        socket = private / "ssh"
        # This foreground helper is a descendant of the bounded human session.
        subprocess.Popen([ssh, "-D", "-a", socket], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.environ["SSH_AUTH_SOCK"] = str(socket)
    gpg = Path("/usr/bin/gpgconf")
    if gpg.is_file():
        key_directory = private / "gnupg"
        key_directory.mkdir(mode=0o700)
        try:
            command(gpg, "--homedir", key_directory, "--launch", "gpg-agent")
            socket = command(gpg, "--homedir", key_directory, "--list-dirs", "agent-socket")
        except (OSError, subprocess.SubprocessError):
            return
        if Path(socket).is_absolute():
            os.environ["WRIT_FIXTURE_GPG_SOCKET"] = socket


def start_xwayland(uid, runtime, wayland):
    xwayland = Path("/usr/bin/Xwayland")
    if not xwayland.is_file():
        return
    deadline = time.monotonic() + 3
    wayland_socket = runtime / wayland
    while time.monotonic() < deadline:
        try:
            info = wayland_socket.lstat()
        except FileNotFoundError:
            time.sleep(0.1)
            continue
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid:
            raise ValueError("Wayland socket differs from the fixture's local desktop")
        break
    else:
        return
    number = 1000 + secrets.randbelow(900)
    if any(os.path.lexists(path) for path in (f"/tmp/.X{number}-lock", f"/tmp/.X11-unix/X{number}")):
        return
    display = f":{number}"
    authority = os.environ["XAUTHORITY"]
    command("/usr/bin/xauth", "-q", "-f", authority,
            input=f"add {display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n")
    subprocess.Popen(
        [xwayland, display, "-rootless", "-nolisten", "tcp", "-auth", authority],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    os.environ["WRIT_FIXTURE_XWAYLAND_DISPLAY"] = display


def start_desktop_services(uid):
    """Start installed guest desktop services inside the human login."""
    runtime = Path("/run/user") / str(uid)
    weston = Path("/usr/bin/weston")
    if weston.is_file():
        display = "wayland-" + str(100 + secrets.randbelow(900))
        if not os.path.lexists(runtime / display):
            subprocess.Popen(
                [weston, "--backend=headless-backend.so", "--socket=" + display, "--idle-time=0"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            os.environ["WAYLAND_DISPLAY"] = display
            try:
                start_xwayland(uid, runtime, display)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
    systemd_user = (SYSTEMCTL, "--user")
    # Each target is optional in development images. The observer will only
    # measure endpoints it verifies as owned by the desktop UID.
    for unit in ("pipewire.socket", "pipewire-pulse.socket", "gnome-keyring-daemon.socket",
                 "xdg-desktop-portal.service"):
        try:
            if command(*systemd_user, "show", "--property=LoadState", "--value", unit) == "loaded":
                command(*systemd_user, "--no-block", "start", unit)
        except (OSError, subprocess.SubprocessError):
            continue


def report_to_observer(endpoint, name, result):
    if (endpoint.parent.parent != Path("/run") or not endpoint.parent.name.startswith("writ-m5-polkit-")
            or endpoint.name != name):
        raise ValueError("desktop report endpoint is outside fixture scope")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(str(endpoint))
        client.sendall(result.encode("ascii") + b"\n")
        if client.recv(1) != b"\n":
            raise ValueError("desktop report was not accepted")


def challenge_worker(uid):
    endpoint = Path(os.environ["WRIT_FIXTURE_POLKIT_SOCKET"])
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline and VT.read_text().strip() != "tty8":
        time.sleep(0.2)
    pid = os.getpid()
    query = polkit_query(pid, process_start(Path("/proc") / str(pid)), uid, POLKIT_CONTROL_ACTION)
    result = subprocess.run(query, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
    report_to_observer(endpoint, "report", polkit_status(result))


def browser_worker():
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        outcome = subprocess.run(
            ["/usr/bin/xdpyinfo"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=3,
        )
        if outcome.returncode == 0 and VT.read_text().strip() == "tty8":
            target = os.environ.get("WRIT_FIXTURE_BROWSER_SOCKET")
            if target is None:
                run_browser()
            else:
                run_browser(authenticated=True, report=lambda result: report_to_observer(
                    Path(target), "browser", result,
                ))
            return
        time.sleep(0.2)
    raise ValueError("desktop browser could not reach the real fixture display")


def session_worker(role, uid):
    if os.getresuid() != (uid,) * 3 or uid == 0:
        raise ValueError("desktop fixture worker has unexpected UID")
    if role == "agent":
        time.sleep(220)
        return
    if role == "challenge":
        challenge_worker(uid)
        return
    if role == "browser":
        browser_worker()
        return
    if role != "human":
        raise ValueError("unknown desktop fixture role")
    display = os.environ["DISPLAY"]
    authority = Path(os.environ["XAUTHORITY"])
    if (re.fullmatch(r":[0-9]{3}", display) is None
            or authority.parent != Path("/home/writ-human")
            or re.fullmatch(r"\.writ-fixture-xauth-[0-9a-f]{32}", authority.name) is None):
        raise ValueError("desktop fixture worker display input is invalid")
    os.umask(0o077)
    fd = os.open(authority, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    command("/usr/bin/xauth", "-q", "-f", authority,
            input=f"add {display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n")
    try:
        serial = install_session_canary()
    except OSError:
        serial = None
    if serial is not None:
        os.environ["WRIT_FIXTURE_KEY"] = str(serial)
    start_credential_agents(uid)
    start_desktop_services(uid)
    if "WRIT_FIXTURE_POLKIT_SOCKET" in os.environ:
        subprocess.Popen([sys.executable, "-EBs", str(Path(__file__).resolve()), "challenge", str(uid)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    browser_binary = browser_program(reviewed_snap="WRIT_FIXTURE_BROWSER_SOCKET" in os.environ)
    if browser_binary is not None and not os.path.lexists(
            browser_profile_path(Path("/home/writ-human"), browser_binary)):
        subprocess.Popen([sys.executable, "-EBs", str(Path(__file__).resolve()), "browser", str(uid)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.environ.get("WRIT_FIXTURE_XORG") == "1":
        interactive_server()
        os.execv(XORG, [str(XORG), display, "vt8", "-keeptty", "-novtswitch", "-nolisten", "tcp",
                        "-noreset", "-auth", str(authority)])
    os.execv("/usr/bin/Xvfb", ["/usr/bin/Xvfb", display, "-nolisten", "tcp", "-noreset",
                             "-auth", str(authority), "-screen", "0", "640x480x24"])


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in (*UNIT, "challenge", "browser"):
        raise SystemExit("use the designated guest desktop fixture controller")
    session_worker(sys.argv[1], int(sys.argv[2]))
