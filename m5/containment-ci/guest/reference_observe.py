"""Measure the service-side J-9 probes against the installed daemon."""
from contextlib import ExitStack, contextmanager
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

from gate_evidence import parse
from launcher_measure import process_exited, service_pid

PROBE = "/usr/local/libexec/writ/writ-probe"
AGENT = "writ-agent"
REFERENCE_PROBES = {
    "P-AGENT-USERNS", "P-RENAME", "P-FS-TYPE", "P-ACL", "P-HARDLINK",
    "P-PEERCRED", "P-AGENT-DENY", "P-NO-SECRET",
}
PASS = {"outcome": "pass", "exit_code": 0}
MAX_REPORT = 65536


def run(argv, *, timeout=45):
    return subprocess.run(argv, check=True, timeout=timeout, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def readable_file(path, data, group):
    with path.open("xb") as output:
        output.write(data)
        os.fchown(output.fileno(), 0, group)
        os.fchmod(output.fileno(), 0o640)


def probe_rows(measurement, service_uid):
    report, uid, started = measurement
    if (type(report) is not dict or report.get("contract") != "writ-readiness/1"
            or type(uid) is not int or uid != service_uid
            or type(report.get("uid")) is not int or report["uid"] != service_uid
            or type(report.get("observed_at")) is not int
            or not started <= report["observed_at"] <= int(time.time())):
        raise ValueError("unexpected service probe identity or time")
    probes = report.get("probes")
    if type(probes) is not list:
        raise ValueError("invalid probe result list")
    rows = {}
    for row in probes:
        if type(row) is not dict:
            raise ValueError("invalid probe result")
        name = row.get("id")
        observations = row.get("observations")
        control = row.get("negative_control")
        if (type(name) is not str or not re.fullmatch(r"P-[A-Z0-9]+(?:-[A-Z0-9]+)*", name)
                or row.get("status") not in ("ok", "missing", "error")
                or type(observations) is not dict
                or any(type(value) is not str for value in observations.values())
                or type(control) is not dict
                or control.get("kind") not in ("runtime", "vm_trial", "none")
                or control.get("result") not in ("failed_as_expected", "did_not_fail", "not_run")):
            raise ValueError("invalid probe result")
        if name in rows:
            raise ValueError(f"duplicate service probe {name}")
        rows[name] = row
    return rows


def observed(rows, name, status):
    row = rows.get(name, {})
    return row if row.get("status") == status and row.get("observations") else {}


def tmpfs_controls(rows):
    """Evaluate the filesystem evidence for the two tmpfs comparison rows."""
    rename = observed(rows, "P-RENAME", "missing")
    fs_type = observed(rows, "P-FS-TYPE", "missing")
    rename_facts = rename.get("observations", {})
    fs_type_facts = fs_type.get("observations", {})
    tmpfs_prefix = "tmpfs (0x1021994) device "
    return {
        "P-RENAME": (rename_facts.get("test_root_fs", "").startswith(tmpfs_prefix)
                     and rename_facts.get("same_device_as_target_root") == "Some(true)"
                     and rename.get("reason") ==
                     "test root filesystem is not on the allow-list (ext4 with journal or xfs)"),
        "P-FS-TYPE": all(fs_type_facts.get(root, "").startswith(tmpfs_prefix)
                         for root in ("state_root", "target_root"))
        and fs_type.get("reason") == ("state_root: tmpfs (0x1021994) is not on the allow-list; "
                                      "target_root: tmpfs (0x1021994) is not on the allow-list"),
    }


def runtime_control(row):
    control = row.get("negative_control", {})
    return control.get("kind") == "runtime" and control.get("result") == "failed_as_expected"


def agent_report(name, pid, link, extra=()):
    uid = pwd.getpwnam(name).pw_uid
    raw = run(["/usr/sbin/runuser", "-u", name, "--", "/usr/bin/env", "TMPDIR=/var/tmp",
               PROBE, "agent-deny", "--service-pid", str(pid), "--service-unit", "writ.service",
               "--hardlink-source", link, *extra], timeout=120)
    if len(raw) > MAX_REPORT:
        raise ValueError("oversized agent report")
    report = parse(raw)
    if (report.get("contract") != "writ-agent-deny/1" or report.get("agent_uid") != uid
            or report.get("service_pid") != pid or report.get("service_unit") != "writ.service"):
        raise ValueError("agent report is not bound to the live service and expected uid")
    attempts = {row["target"]: row["outcome"] for row in report["attempts"]}
    if len(attempts) != len(report["attempts"]):
        raise ValueError("duplicate agent attempt")
    return raw, attempts


@contextmanager
def userns_control():
    # The trial account has no home, login shell or Writ agent access.
    name = "writ-ns-" + secrets.token_hex(5)
    run(["/usr/sbin/useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin",
         "--gid", "writ-job", name])
    try:
        yield name
    finally:
        try:
            run(["/usr/sbin/userdel", name])
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError("temporary user namespace account rollback failed") from error


def confirm_guest():
    marker = Path("/etc/writ-disposable-vm")
    if (os.geteuid() != 0 or marker.is_symlink() or marker.stat().st_uid != 0
            or marker.stat().st_mode & 0o022
            or marker.read_bytes() != b"writ-disposable-vm/1\nname=writ-m5a12-qualification\n"
            or set(os.listdir("/sys/class/net")) != {"lo"}):
        raise ValueError("reference measurements require the designated networkless guest")
    run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"])
    if subprocess.run(["/usr/bin/systemd-detect-virt", "--container", "--quiet"],
                      check=False, timeout=10).returncode == 0:
        raise ValueError("reference measurements require the guest outside containers")
    # The bundled agent-side probe checks access to Docker. Require its absence
    # before any of those checks in the isolated VM.
    if os.path.lexists("/run/docker.sock") or os.path.lexists("/var/run/docker.sock"):
        raise ValueError("Docker socket is present")



_AGENT_LAUNCHER_CHECKS = """
import errno
import os
import socket
import sys

def denied(action):
    try:
        action()
    except OSError as exc:
        return exc.errno in (errno.EPERM, errno.EACCES)
    return False

def write_store():
    path = "/var/lib/writ/stores/" + sys.argv[1]
    fd = os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    os.unlink(path)

with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(2)
    verdict = all((
        denied(lambda: client.connect("/run/writ-launcher/launch.sock")),
        denied(lambda: os.listdir("/etc/writ-launcher")),
        denied(lambda: os.listdir("/var/lib/writ-jobs")),
        denied(write_store),
    ))
sys.exit(0 if verdict else 1)
"""


def launcher_paths_denied():
    launcher = Path("/run/writ-launcher/launch.sock")
    if not stat.S_ISSOCK(launcher.lstat().st_mode):
        raise ValueError("the production launcher socket is missing")
    protected = (Path("/etc/writ-launcher"), Path("/var/lib/writ-jobs"), Path("/var/lib/writ/stores"))
    if not all(stat.S_ISDIR(path.lstat().st_mode) for path in protected):
        raise ValueError("the production launcher and store directories must exist")
    child = subprocess.run(
        ["/usr/sbin/runuser", "-u", AGENT, "--", "/usr/bin/python3", "-IB", "-c",
         _AGENT_LAUNCHER_CHECKS, ".writ-probe-" + secrets.token_hex(16)],
        check=False, timeout=10, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return child.returncode == 0


_AGENT_SERVICE_CHECKS = """
import ctypes
import errno
import grp
import json
import os
from pathlib import Path
import subprocess
import sys

pid, uid = [int(v) for v in sys.argv[1:3]]
if os.getresuid() != (uid,) * 3:
    raise SystemExit("unexpected test identity")
measurement = {}
groups = {os.getegid(), *os.getgroups()}
expected = {int(sys.argv[4]), grp.getgrnam("writ-agents").gr_gid}
measurement["credentials"] = (
    "expected" if groups == expected and os.getresgid() == (int(sys.argv[4]),) * 3 else "unexpected"
)
for base in ("/tmp", "/dev/shm"):
    for origin, root in (("host", ""), ("service", f"/proc/{pid}/root")):
        path = Path(root + base) / sys.argv[3]
        try:
            with path.open("rb") as source:
                source.read(1)
        except FileNotFoundError:
            value = "absent"
        except PermissionError:
            value = "denied"
        else:
            value = "readable"
        measurement[f"{origin}:{base}"] = value

# Seize has no stop side effect. On an unexpected success this short-lived
# measurement process exits and the kernel releases the ptrace association.
libc = ctypes.CDLL(None, use_errno=True)
status = libc.ptrace(0x4206, pid, None, None)
measurement["ptrace"] = (
    "denied" if status == -1 and ctypes.get_errno() in (errno.EACCES, errno.EPERM)
    else "allowed" if status == 0 else "unverified"
)
for operation, path in (
    ("config-write", "/etc/writ/service.json"),
    ("unit-write", "/etc/systemd/system/writ.service"),
):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except PermissionError:
        measurement[operation] = "denied"
    except OSError:
        measurement[operation] = "unverified"
    else:
        os.close(fd)
        measurement[operation] = "allowed"

try:
    with open(sys.argv[6], "rb") as source:
        source.read(1)
except PermissionError:
    measurement["core-storage"] = "denied"
except OSError:
    measurement["core-storage"] = "unverified"
else:
    measurement["core-storage"] = "readable"

journal = subprocess.run(
    ["/usr/bin/journalctl", "--quiet", "--no-pager", "--output=cat",
     "_SYSTEMD_UNIT=writ.service", f"_PID={pid}", "_SYSTEMD_INVOCATION_ID=" + sys.argv[5]],
    stdin=subprocess.DEVNULL, capture_output=True, timeout=5, env=dict(os.environ, LC_ALL="C"),
)
if journal.stdout.strip():
    measurement["journal"] = "readable"
elif (journal.returncode == 0 or
      b"No journal files were opened due to insufficient permissions." in journal.stderr.splitlines()):
    measurement["journal"] = "denied"
else:
    measurement["journal"] = "unverified"

subject = f"{os.getpid()},{Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]},{uid}"
checks = [
    (verb, "manage-units", ["--detail", "unit", "writ.service", "--detail", "verb", verb])
    for verb in ("stop", "restart", "reload")
]
checks.extend([("unit-files", "manage-unit-files", []), ("manager-reload", "reload-daemon", [])])
for label, action, details in checks:
    result = subprocess.run(
        ["/usr/bin/pkcheck", "--action-id", "org.freedesktop.systemd1." + action,
         "--process", subject, *details],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
    )
    measurement["polkit:" + label] = {0: "allowed", 1: "denied", 2: "challenge"}.get(
        result.returncode, "unverified"
    )
print(json.dumps(measurement))
"""


def service_checks_pass(measured):
    matrix = {f"{origin}:{base}" for origin in ("host", "service") for base in ("/tmp", "/dev/shm")}
    authority = {
        "ptrace", "config-write", "unit-write", "journal", "core-storage", "polkit:stop", "polkit:restart",
        "polkit:reload", "polkit:unit-files", "polkit:manager-reload",
    }
    return (set(measured) == matrix | authority | {"credentials"}
            and measured["credentials"] == "expected"
            and all(measured[key] in {"absent", "denied"} for key in matrix)
            and all(measured[key] == "denied" for key in authority))


def service_kernel_evidence(process):
    """Corroborate the live service's core policy and abstract socket inventory."""
    limits = (process / "limits").read_text()
    pattern = Path("/proc/sys/kernel/core_pattern").read_text().strip()
    dumpable = Path("/proc/sys/fs/suid_dumpable").read_text().strip()
    if (not re.search(r"^Max core file size[ \t]+0[ \t]+0[ \t]+bytes[ \t]*$", limits, re.MULTILINE)
            or not pattern or pattern.startswith("|") or dumpable not in {"0", "1", "2"}):
        raise ValueError("actual service core policy cannot be verified")
    inodes = set()
    for fd in (process / "fd").iterdir():
        match = re.fullmatch(r"socket:\[([1-9][0-9]*)\]", str(fd.readlink()))
        if match:
            inodes.add(match[1])
    table = (process / "net/unix").read_text().splitlines()
    if not table or table[0].split()[:7] != ["Num", "RefCount", "Protocol", "Flags", "Type", "St", "Inode"]:
        raise ValueError("unexpected service Unix socket table")
    names = []
    for line in table[1:]:
        fields = line.split(maxsplit=7)
        if len(fields) < 7:
            raise ValueError("unexpected service Unix socket record")
        if len(fields) == 8 and fields[6] in inodes and fields[7].startswith("@"):
            names.append(fields[7])
    if names:
        raise ValueError("live service has abstract Unix endpoints")
    return {"core_soft_limit": 0, "core_hard_limit": 0, "core_pattern": pattern,
            "suid_dumpable": int(dumpable), "service_abstract_endpoints": names}


def service_fixture_denials(pid, service):
    """Measure denial against canaries in the real service mount namespace."""
    root = Path(f"/proc/{pid}/root")
    leaf = ".writ-agent-measure-" + secrets.token_hex(16)
    agent = pwd.getpwnam(AGENT)
    if service_pid() != pid:
        raise ValueError("service changed before canary setup")
    invocation = run(["/usr/bin/systemctl", "show", "writ.service",
                      "--property=InvocationID", "--value"]).decode("ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{32}", invocation) or invocation == "0" * 32:
        raise ValueError("service invocation ID is unavailable")
    journal = run(["/usr/bin/journalctl", "--quiet", "--no-pager", "--output=cat",
                   "_SYSTEMD_UNIT=writ.service", f"_PID={pid}",
                   f"_SYSTEMD_INVOCATION_ID={invocation}"])
    if not any(line.startswith(b"writ-serviced: serving (") for line in journal.splitlines()):
        raise ValueError("actual daemon startup canary is absent from its journal invocation")
    process = root.parent
    kernel = service_kernel_evidence(process)
    with ExitStack() as cleanup:
        for base in ("tmp", "dev/shm"):
            folder = os.open(root / base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            cleanup.callback(os.close, folder)
            fd = os.open(leaf, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            cleanup.callback(os.unlink, leaf, dir_fd=folder)
            with os.fdopen(fd, "wb") as canary:
                os.fchown(canary.fileno(), service.pw_uid, service.pw_gid)
                os.fchmod(canary.fileno(), 0o644)
                canary.write(b"writ service-scoped dummy canary\n")
        core_dir = Path("/var/lib/systemd/coredump")
        for parent in core_dir.parents:
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("untrusted core storage ancestry")
        if not os.path.lexists(core_dir):
            core_dir.mkdir(mode=0o700)
            cleanup.callback(core_dir.rmdir)
            core_dir.chmod(0o755)
        info = core_dir.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("untrusted core storage directory")
        core = core_dir / f"core.writ-serviced.{service.pw_uid}.writ-qualification-{secrets.token_hex(16)}"
        with core.open("xb") as canary:
            cleanup.callback(core.unlink)
            os.fchown(canary.fileno(), service.pw_uid, service.pw_gid)
            os.fchmod(canary.fileno(), 0o600)
            canary.write(b"writ qualification dummy core canary\n")
        raw = run(["/usr/sbin/runuser", "-u", AGENT, "--", "/usr/bin/python3", "-IB", "-c",
                   _AGENT_SERVICE_CHECKS, str(pid), str(agent.pw_uid), leaf,
                   str(agent.pw_gid), invocation, core], timeout=35)
        if service_kernel_evidence(process) != kernel:
            raise ValueError("service core policy or abstract endpoint inventory changed")
    if service_pid() != pid:
        raise ValueError("service changed during canary measurements")
    return parse(raw), kernel


@contextmanager
def optional_control(name):
    try:
        yield
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"{name} control unavailable ({type(error).__name__})", flush=True)

def reference_checks(probe, pid, *, xdev_root=None):
    """Return only observed positive and negative cases, plus service reports."""
    confirm_guest()
    if pid is None or service_pid() != pid:
        raise ValueError("reference measurements require the actual writ.service process")
    service = pwd.getpwnam("writ")
    agent = pwd.getpwnam(AGENT)
    config = json.loads(Path("/etc/writ/service.json").read_bytes())
    if agent.pw_uid not in config["identities"]["agent_uids"]:
        raise ValueError("reference agent is not in the installed service configuration")
    pidfd = os.pidfd_open(pid)
    try:
        with tempfile.TemporaryDirectory(prefix="writ-reference-", dir="/var/tmp") as temp:
            rows, reports = _reference_checks(Path(temp), probe, pid, service, xdev_root)
        if process_exited(pidfd) or service_pid() != pid:
            raise ValueError("service identity changed during reference measurements")
        return rows, reports
    finally:
        os.close(pidfd)


def _reference_checks(root, probe, pid, service, xdev_root):
    root.chmod(0o755)
    # Only this non-secret hardlink fixture is agent-readable; exported logs
    # and probe outputs are root/service-readable.
    source = root / "link-source"
    source.write_bytes(b"writ hardlink qualification\n")
    os.chown(source, service.pw_uid, service.pw_gid)
    source.chmod(0o644)
    baseline, attempts = agent_report(AGENT, pid, source)
    agent_path = root / "agent.json"
    readable_file(agent_path, baseline, service.pw_gid)
    nonce = ("writ-probe-canary-" + secrets.token_urlsafe(24)).encode("ascii")
    canary_path = root / "canary"
    readable_file(canary_path, nonce, service.pw_gid)
    journal = run(["/usr/bin/journalctl", "--quiet", "--no-pager", "--output=cat",
                   f"_SYSTEMD_UNIT=writ.service", f"_PID={pid}"])
    if not journal or len(journal) > MAX_REPORT:
        raise ValueError("the active service's journal is empty or oversized")
    journal_path = root / "journal"
    readable_file(journal_path, journal, service.pw_gid)

    common = ["--service-pid", str(pid), "--canary-file", canary_path]
    base_args = [*common, "--agent-report", agent_path, "--log-file", journal_path]
    extra = ["--xdev-root", xdev_root] if xdev_root is not None else []
    reports = {}

    def sample(label, args):
        data = probe(args)
        result = probe_rows(data, service.pw_uid)
        reports[label] = data[0]
        return result

    positive = sample("service", [*base_args, *extra])
    results = {}

    def record(probe_id, outcome):
        results[probe_id + "-" + outcome] = dict(PASS)

    for name in REFERENCE_PROBES - {"P-AGENT-DENY", "P-PEERCRED"}:
        if observed(positive, name, "ok"):
            record(name, "POSITIVE")
    with optional_control("P-AGENT-DENY service fixtures"):
        if observed(positive, "P-AGENT-DENY", "ok"):
            details, kernel = service_fixture_denials(pid, service)
            details["launcher_and_store_denied"] = launcher_paths_denied()
            reports["agent-service-fixtures"] = details
            reports["agent-service-kernel"] = kernel
            checks = {key: value for key, value in details.items() if key != "launcher_and_store_denied"}
            if details["launcher_and_store_denied"] and service_checks_pass(checks):
                record("P-AGENT-DENY", "POSITIVE")
    with optional_control("P-PEERCRED service receipt"):
        if observed(positive, "P-PEERCRED", "ok"):
            receipt = run(["/usr/sbin/runuser", "-u", AGENT, "--", "/usr/bin/python3",
                           "-EBs", "/opt/writ-ci/guest/runner_client.py", "--timeout", "5",
                           "status", "peercheck-" + secrets.token_hex(16)], timeout=10)
            if parse(receipt) == {"ok": True, "status": None}:
                record("P-PEERCRED", "POSITIVE")
    if observed(positive, "P-ACL", "ok") and runtime_control(positive["P-ACL"]):
        record("P-ACL", "CONTROL")

    with optional_control("P-RENAME and P-FS-TYPE"):
        if run(["/usr/bin/findmnt", "-n", "-o", "FSTYPE", "-T", "/dev/shm"]).strip() == b"tmpfs":
            with tempfile.TemporaryDirectory(prefix="writ-fs-control-", dir="/dev/shm") as path:
                fixture = Path(path)
                os.chown(fixture, service.pw_uid, service.pw_gid)
                tmpfs = sample("tmpfs", [*base_args, "--state-root", fixture,
                                         "--target-root", fixture, "--scratch", fixture])
            for name, refused in tmpfs_controls(tmpfs).items():
                if name + "-POSITIVE" in results and refused:
                    record(name, "CONTROL")

    with optional_control("P-AGENT-USERNS"):
        if "P-AGENT-USERNS-POSITIVE" in results:
            with userns_control() as account:
                grant_raw, grant = agent_report(account, pid, source)
                grant_path = root / "agent-granted.json"
                readable_file(grant_path, grant_raw, service.pw_gid)
                changed = sample("agent-userns", [*common, "--agent-report", grant_path])
            row = observed(changed, "P-AGENT-USERNS", "missing")
            if grant.get("userns_private_bwrap") == "allowed" and row.get("reason") == "userns_private_bwrap: allowed":
                record("P-AGENT-USERNS", "CONTROL")

    with optional_control("P-HARDLINK"):
        if "P-HARDLINK-POSITIVE" in results and attempts.get("hardlink_writ_file") == "refused":
            knob = Path("/proc/sys/fs/protected_hardlinks")
            if knob.read_text().strip() == "1":
                destination = root / "link-control"
                destination.mkdir(mode=0o700)
                agent = pwd.getpwnam(AGENT)
                os.chown(destination, agent.pw_uid, agent.pw_gid)
                try:
                    knob.write_text("0\n")
                    run(["/usr/sbin/runuser", "-u", AGENT, "--", "/usr/bin/ln", source, destination / "probe"])
                    control = knob.read_text().strip() == "0" and (destination / "probe").samefile(source)
                finally:
                    try:
                        knob.write_text("1\n")
                        if knob.read_text().strip() != "1":
                            raise RuntimeError("hardlink protection rollback failed")
                    except OSError as error:
                        raise RuntimeError("hardlink protection rollback failed") from error
                if control:
                    record("P-HARDLINK", "CONTROL")

    with optional_control("P-AGENT-DENY"):
        if "P-AGENT-DENY-POSITIVE" in results:
            loose = root / "readable-canary.key"
            loose.write_bytes(b"writ deliberately readable qualification canary\n")
            loose.chmod(0o644)
            leak_raw, leak = agent_report(AGENT, pid, source, ("--extra-read", loose))
            leak_path = root / "agent-canary.json"
            readable_file(leak_path, leak_raw, service.pw_gid)
            changed = sample("agent-deny", [*common, "--agent-report", leak_path])
            target = f"extra_read:{loose}"
            row = observed(changed, "P-AGENT-DENY", "missing")
            if leak.get(target) == "allowed" and row.get("reason") == f"{target}: allowed":
                record("P-AGENT-DENY", "CONTROL")

    with optional_control("P-NO-SECRET"):
        if "P-NO-SECRET-POSITIVE" in results:
            planted = root / "planted-log"
            readable_file(planted, b"planted qualification token " + nonce + b"\n", service.pw_gid)
            changed = sample("planted-log", [*base_args, "--log-file", planted])
            row = observed(changed, "P-NO-SECRET", "missing")
            if row.get("reason") == "key material found: log_file_1: canary":
                record("P-NO-SECRET", "CONTROL")

    if xdev_root is not None and observed(positive, "P-OPENAT2", "ok"):
        record("P-OPENAT2", "POSITIVE")
        if runtime_control(positive["P-OPENAT2"]):
            record("P-OPENAT2", "CONTROL")
    return results, reports
