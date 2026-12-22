"""Measure the verified gate and the real workload in one launcher instance."""
from contextlib import ExitStack
from pathlib import Path
import pwd
import re

from launcher_checks import UNIT, successful
from launcher_measure import (
    collect, descriptors_clean, launcher_workspace_gone, observe_descriptor_job, process_exited,
    release_launcher_pins,
)

PROC = Path("/proc")
COMMAND = b"busybox\x00sleep\x006\x00"
LIMITS = {"Max open files": 64, "Max file size": 1048576, "Max pending signals": 64,
          "Max core file size": 0, "Max processes": 256, "Max msgqueue size": 819200,
          "Max locked memory": 65536}


def workload_identity(group, job_id, opened):
    instance = group.parent.name
    if not UNIT.fullmatch(instance):
        return {}
    observed = observe_descriptor_job(group, COMMAND, job_id, opened)
    if not observed or not descriptors_clean(observed["live_descriptors"]):
        return {}
    pid = str(observed["workload_pid"])
    proc = PROC / pid
    status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
    account = pwd.getpwnam("writ-job")
    limits = (proc / "limits").read_text()
    label = (proc / "attr/current").read_text().strip()
    oom_score = (proc / "oom_score_adj").read_text().strip()
    if (status["NoNewPrivs"].strip() != "1"
            or status["Uid"].split() != [str(account.pw_uid)] * 4
            or status["Gid"].split() != [str(account.pw_gid)] * 4 or status["Groups"].strip()
            or any(not re.fullmatch("0+", status[cap].strip()) for cap in ("CapEff", "CapPrm"))
            or label != "writ-bwrap//&writ-job-child (enforce)"
            or oom_score != "500"
            or not all(re.search(rf"^{name}\s+{value}\s+{value}\s", limits, re.MULTILINE)
                       for name, value in LIMITS.items())):
        return {}
    if (pid not in (group / "cgroup.procs").read_text().split()
            or process_exited(observed["workload_pidfd"])
            or (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] != observed["workload_start_ticks"]):
        return {}
    return {"gate_pid": pid, "job_unit": instance, "descriptors": observed["live_descriptors"],
            "apparmor": label, "oom_score_adj": oom_score, "workload_pidfd": observed["workload_pidfd"],
            "launcher_pid": observed["launcher_pid"], "launcher_invocation": observed["launcher_invocation"],
            "direct_pid": observed["direct_pid"], "workload_start_ticks": observed["workload_start_ticks"],
            "cap_effective": status["CapEff"].strip(), "cap_permitted": status["CapPrm"].strip(),
            "no_new_privileges": status["NoNewPrivs"].strip(), "limits": limits,
            "uids": status["Uid"].split(), "gids": status["Gid"].split(), "groups": []}


def job_identity_test(binding):
    token = binding["run_id"][:16]
    if not re.fullmatch("[0-9a-f]{16}", token):
        return {}
    label = "job-identity"
    marker = f"{label}-{token}"
    pins = release_launcher_pins()
    if not pins:
        return {}
    finished = {}

    def accept(result):
        if (not successful(result) or result.get("result_reason") != "exited"
                or result.get("result_cgroup_kill_used") != "true" or result.get("peer_uid") != "0"
                or result.get("hello_build") != "release"
                or any(result.get(field) != digest for field, digest in pins.items())):
            return False
        finished.update(result)
        return True

    with ExitStack() as opened:
        measured = collect(
            binding, label,
            f"#!/bin/sh\nprintf '%s\\n' {marker} >/work/m5a12-live\nexec busybox sleep 6\n",
            marker=(marker + "\n").encode("ascii"),
            sample=lambda group: workload_identity(group, marker, opened), accept=accept,
        )
        if not measured or not process_exited(measured.pop("workload_pidfd"), 500):
            return {}
        if not launcher_workspace_gone(measured["job_unit"]):
            return {}
        return measured | {"launcher_result": finished, "workload_exited": True, "workspace_removed": True}
