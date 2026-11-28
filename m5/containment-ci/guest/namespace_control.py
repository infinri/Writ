"""Compare exact launcher jobs against inert guest-local namespace canaries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import struct
import subprocess

from job_identity_control import FAULT_LAUNCHER, JOURNAL, observe_fault_workload
from launcher_checks import SLICE, successful
from launcher_measure import (
    NETWORK_HELPER, abstract_canary, collect, completed_release_probe, descriptor_gate_record,
    external_canary, launcher_workspace_gone, network_script, pid_visibility_script,
    process_exited, protected_executable, release_launcher_pins, roundtrip,
)


def token_for(binding):
    run_id = binding["run_id"]
    if not re.fullmatch("[0-9a-f]{64}", run_id):
        raise ValueError("invalid namespace control attempt")
    return run_id[:16]


def comparison(binding, label, script, marker, namespace, pins):
    outcome = {}

    def accept(result):
        outcome.update(result)
        return (successful(result) and result.get("result_reason") == "exited"
                and result.get("result_cgroup_kill_used") == "true" and result.get("peer_uid") == "0"
                and result.get("hello_build") == "test-faults" and set(pins) ==
                {"hello_launcher_digest", "hello_exec_digest"}
                and all(re.fullmatch("sha256:[0-9a-f]{64}", pin) and result.get(field) == pin
                        for field, pin in pins.items()))

    with ExitStack() as opened:
        def sample(group):
            workload = observe_fault_workload(group, opened)
            if not workload:
                return {}
            process = Path("/proc") / str(workload["workload_pid"])
            measured = {
                "live_namespace": os.readlink(f"/proc/{workload['workload_pid']}/ns/{namespace}"),
                "launcher_namespace": os.readlink(f"/proc/{workload['launcher_pid']}/ns/{namespace}"),
            }
            if namespace == "pid":
                measured["inherited_proc_readonly"] = proc_readonly(process / "mountinfo")
            return workload | measured

        measured = collect(binding, label, script, marker=(marker + "\n").encode("ascii"),
                           sample=sample, accept=accept)
        handle = measured.pop("workload_pidfd", None)
        if handle is None or not process_exited(handle, 500):
            return {}
        unit = measured["unit"]
        if not launcher_workspace_gone(unit):
            return {}
        subprocess.run(["/usr/bin/journalctl", "--sync"], check=True, timeout=5)
        raw = subprocess.run([*JOURNAL, "--unit", unit, f"_EXE={FAULT_LAUNCHER}", "_UID=0"],
                             check=True, capture_output=True, text=True, timeout=5).stdout
        gate = descriptor_gate_record(raw, unit, marker, measured["workload_pid"], executable=FAULT_LAUNCHER)
        if not gate or gate["launcher_pid"] != measured["launcher_pid"]:
            return {}
        return measured | gate | {"job_result": outcome, "workspace_removed": True}


def serve_nonce(listener, nonce, reply, peer_identity=None):
    listener.settimeout(8)
    try:
        with listener.accept()[0] as connection:
            connection.settimeout(1)
            credentials = None
            if peer_identity is not None:
                raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                pid, uid, gid = struct.unpack("3i", raw)
                if pid <= 1 or (uid, gid) != peer_identity:
                    raise ValueError("wrong abstract canary peer")
                process = Path(f"/proc/{pid}")
                with ExitStack() as opened:
                    handle = os.pidfd_open(pid)
                    opened.callback(os.close, handle)
                    if not (process / "exe").samefile(NETWORK_HELPER):
                        raise ValueError("abstract canary peer executable changed")
                    identity = proc_fields(process)
                    credentials = {"pid": pid, "parent_pid": int(identity[1]),
                                   "start_ticks": identity[19], "uid": uid, "gid": gid,
                                   "cgroup": (process / "cgroup").read_text().strip()}
                    if process_exited(handle) or proc_fields(process)[19] != identity[19]:
                        raise ValueError("abstract canary peer changed during observation")
            with connection.makefile("rb") as inbound:
                if inbound.read(len(nonce)) != nonce:
                    raise ValueError("wrong network canary nonce")
            connection.sendall(reply)
            return {"received": nonce.decode("ascii"), "reply": reply.decode("ascii"),
                    "credentials": credentials}
    finally:
        listener.settimeout(1)


def ordinary_network_result(result, host_namespace):
    namespace = result.get("netns", "")
    return (re.fullmatch(r"net:\[[1-9][0-9]*\]", namespace) is not None and namespace != host_namespace
            and result == {"netns": namespace, "interfaces": "lo,", "routes": "0",
                           "external": "no-route", "abstract": "absent", "abstract_connect": "refused"})


def same_abstract_peer(credentials, workload):
    """The connecting helper must be a child of the exact observed workload."""
    group = SLICE.relative_to("/sys/fs/cgroup") / workload["unit"] / "job"
    return (credentials["cgroup"] == f"0::/{group}"
            and credentials["parent_pid"] == workload["workload_pid"]
            and credentials["pid"] not in {
                workload["workload_pid"], workload["launcher_pid"], workload["direct_pid"],
            }
            and int(credentials["start_ticks"]) >= int(workload["workload_start_ticks"]))


def network_control(binding, activate_fault):
    token = token_for(binding)
    label = "network-visible"
    marker = f"{label}-{token}"
    name = "writ-m5a12-" + token
    host_ns = os.readlink("/proc/self/ns/net")
    release = release_launcher_pins()
    identity = pwd.getpwnam("writ-job")
    if not release or protected_executable(NETWORK_HELPER) is None:
        return {}
    with external_canary() as external, abstract_canary(name) as abstract:
        address = external.getsockname()
        abstract_address = "\0" + name
        roundtrip(external, address)
        roundtrip(abstract, abstract_address)
        nonce = secrets.token_hex(16)
        expected_routes = str(len(Path("/proc/net/route").read_text().splitlines()) - 1)
        ordinary = network_script(address[1], token, nonce, inert_only=True)
        before = completed_release_probe(binding, "network-before", ordinary, release)
        if not ordinary_network_result(before, host_ns):
            return {}
        with activate_fault(label) as pins:
            with ThreadPoolExecutor(max_workers=2) as workers:
                external_reply = secrets.token_hex(16).encode("ascii")
                abstract_reply = secrets.token_hex(16).encode("ascii")
                tcp = workers.submit(serve_nonce, external, nonce.encode("ascii"), external_reply)
                unix = workers.submit(serve_nonce, abstract, nonce.encode("ascii"), abstract_reply,
                                      (identity.pw_uid, identity.pw_gid))
                measured = comparison(
                    binding, label, network_script(address[1], token, nonce, inert_only=True, marker=marker),
                    marker, "net", pins,
                )
                if not measured:
                    return {}
                endpoints = {"tcp": tcp.result(timeout=10), "abstract": unix.result(timeout=10)}
            if any(measured.get(field) != expected for field, expected in {
                "netns": host_ns, "live_namespace": host_ns, "launcher_namespace": host_ns,
                "interfaces": "lo,", "routes": expected_routes, "external": "reachable",
                "external_reply": external_reply.decode("ascii"), "abstract": "visible",
                "abstract_connect": "reachable", "abstract_connect_reply": abstract_reply.decode("ascii"),
            }.items()):
                return {}
            if not same_abstract_peer(endpoints["abstract"]["credentials"], measured):
                return {}
        after = completed_release_probe(binding, "network-restored", ordinary, release)
        if not ordinary_network_result(after, host_ns):
            return {}
        roundtrip(external, address)
        roundtrip(abstract, abstract_address)
    return {"launcher": measured, "listeners": endpoints, "ordinary_before": before,
            "ordinary_after": after, "canaries_removed": True}


def proc_fields(process):
    return (process / "stat").read_text().rsplit(")", 1)[1].split()


def proc_start_ticks(process):
    return proc_fields(process)[19]


def proc_readonly(mountinfo):
    views = []
    for row in mountinfo.read_text().splitlines():
        mount, filesystem = row.split(" - ", 1)
        fields = mount.split()
        if fields[4] == "/proc":
            views.append(fields[3] == "/" and filesystem.split()[0] == "proc"
                         and "ro" in fields[5].split(","))
    return views == [True]


@contextmanager
def pid_canary():
    binary = Path("/usr/bin/sleep")
    expected = protected_executable(binary)
    if expected is None:
        raise ValueError("no protected process canary")
    with subprocess.Popen([str(binary), "90"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as target:
        started = None
        handle = None
        try:
            handle = os.pidfd_open(target.pid)
            process = Path(f"/proc/{target.pid}")
            started = proc_start_ticks(process)
            information = (process / "exe").stat()
            if (target.pid <= 8 or not started.isdecimal() or process_exited(handle)
                    or (information.st_dev, information.st_ino) != expected
                    or (process / "exe").readlink() != binary):
                raise ValueError("unbound process canary")
            yield process, handle, started
        finally:
            if target.poll() is None:
                target.kill()
            target.wait(timeout=5)
            if handle is not None:
                dead = process_exited(handle)
                os.close(handle)
                if not dead:
                    raise ValueError("process canary still alive")
            if started is not None:
                try:
                    remaining = proc_start_ticks(Path(f"/proc/{target.pid}"))
                except FileNotFoundError:
                    remaining = None
                if remaining == started:
                    raise ValueError("original process canary remains in procfs")


def ordinary_pid_result(result, host_namespace):
    namespace = result.get("pidns", "")
    count = result.get("processes", "")
    return (re.fullmatch(r"pid:\[[1-9][0-9]*\]", namespace) is not None and namespace != host_namespace
            and count.isascii() and count.isdecimal() and 0 < int(count) <= 8
            and result.get("proc") == "absent" and result.get("signal") == "refused")


def pid_control(binding, activate_fault):
    label = "pid-visible"
    marker = f"{label}-{token_for(binding)}"
    release = release_launcher_pins()
    host_ns = os.readlink("/proc/self/ns/pid")
    if not release:
        return {}
    with pid_canary() as (process, handle, start_ticks):
        canary_group = (process / "cgroup").read_text().strip()
        if (os.readlink(process / "ns/pid") != host_ns or not canary_group.startswith("0::/")
                or "/writ-jobs.slice/" in canary_group):
            return {}
        ordinary = pid_visibility_script(int(process.name))
        before = completed_release_probe(binding, "pid-before", ordinary, release)
        if not ordinary_pid_result(before, host_ns):
            return {}
        script = ordinary + f"""
printf 'canary_start_ticks=%s\n' "$(busybox awk '{{print $22}}' /proc/{process.name}/stat)"
printf '%s\n' {marker} > /work/m5a12-live
exec busybox sleep 6
"""
        with activate_fault(label) as pins:
            measured = comparison(binding, label, script, marker, "pid", pins)
            count = measured.get("processes", "")
            if (process_exited(handle) or proc_start_ticks(process) != start_ticks
                    or os.readlink(process / "ns/pid") != host_ns
                    or (process / "cgroup").read_text().strip() != canary_group
                    or not count.isascii() or not count.isdecimal() or int(count) <= 0
                    or any(measured.get(field) != expected for field, expected in {
                        "pidns": host_ns, "live_namespace": host_ns, "launcher_namespace": host_ns,
                        "proc": "visible", "signal": "refused", "canary_start_ticks": start_ticks,
                        "inherited_proc_readonly": True,
                    }.items())):
                return {}
        after = completed_release_probe(binding, "pid-restored", ordinary, release)
        if (not ordinary_pid_result(after, host_ns) or process_exited(handle)
                or proc_start_ticks(process) != start_ticks or os.readlink(process / "ns/pid") != host_ns
                or (process / "cgroup").read_text().strip() != canary_group):
            return {}
    return {"launcher": measured, "canary": {"pid": int(process.name), "start_ticks": start_ticks,
                                             "cgroup": canary_group},
            "ordinary_before": before, "ordinary_after": after, "canary_removed": True}
