"""Measure identity refusal and early gate EOF in distinct disposable jobs."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess

from job_identity import COMMAND
from launcher_checks import SLICE, UNIT, job, launch, successful
from launcher_measure import (
    collect, job_processes, launcher_workspace_gone, live_descriptors, process_exited,
    release_launcher_pins,
)

FAULT_LAUNCHER = Path("/opt/writ-ci/fault/writ-job-launcher")
GATE_EOF = "qualification-gate-eof"
JOURNAL = ["/usr/bin/journalctl", "--quiet", "--no-pager", "--boot", "--output=json"]
REFUSAL = re.compile(
    r"writ-job-launcher: qualification pre-gate refused: job (?P<job>[a-z0-9-]+) "
    r"direct (?P<direct>[1-9][0-9]*) sandbox child (?P<child>[1-9][0-9]*) reason (?P<reason>.+)"
)


def refusal_evidence(raw, unit, name, mode, *, source_gid):
    entries = [json.loads(line) for line in raw.splitlines()]
    if not UNIT.fullmatch(unit) or not entries:
        return {}
    matches = []
    for entry in entries:
        match = REFUSAL.fullmatch(entry.get("MESSAGE", ""))
        if match is not None and match["job"] == name:
            matches.append((entry, match))
    if len(matches) != 1:
        return {}
    entry, match = matches[0]
    invocation = entry.get("_SYSTEMD_INVOCATION_ID", "")
    pid = entry.get("_PID", "")
    if (not re.fullmatch("[0-9a-f]{32}", invocation)
            or not re.fullmatch("[1-9][0-9]*", pid)
            or len({pid, match["direct"], match["child"]}) != 3):
        return {}
    records = [record for record in entries if record.get("_SYSTEMD_INVOCATION_ID") == invocation]
    if any(record.get("_EXE") != str(FAULT_LAUNCHER) or record.get("_UID") != "0"
           or record.get("_SYSTEMD_UNIT") != unit or record.get("_PID") != pid for record in records):
        return {}
    messages = [record["MESSAGE"] for record in records]
    eof = f"writ-job-launcher: qualification gate closed early: job {name}"
    if any(message.startswith(f"writ-job-launcher: pre-gate verified: job {name} ")
           for message in messages):
        return {}
    if mode == "skip-setgroups":
        if (match["reason"] not in {f"pid {match[field]}: supplementary groups [{source_gid}]"
                                    for field in ("direct", "child")}
                or eof in messages):
            return {}
    elif (mode != GATE_EOF or match["reason"] != "qualification injected verification refusal"
          or messages.count(eof) != 1 or messages.index(eof) <= messages.index(entry["MESSAGE"])):
        return {}
    return {"unit": unit, "invocation": invocation, "launcher_pid": int(pid),
            "direct_pid": int(match["direct"]), "child_pid": int(match["child"]),
            "refusal": match["reason"], "eof_observed": mode == GATE_EOF}


def failed_start(result, pins):
    return (result.get("connected"), result.get("hello"), result.get("peer_uid"),
            result.get("hello_build"), result.get("started"), result.get("outcome"),
            result.get("result_reason"), result.get("result_cgroup_kill_used"),
            result.get("result_populated_zero")) == (
                "1", "1", "0", "test-faults", "0", "finished", "start_failed", "true", "true",
            ) and set(pins) == {"hello_launcher_digest", "hello_exec_digest"} and all(
                re.fullmatch("sha256:[0-9a-f]{64}", pin) and result.get(field) == pin
                for field, pin in pins.items()
            )


def request_digest(path):
    request = json.loads(path.read_bytes())
    canonical = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def observe_fault_workload(group, opened):
    workload = live_descriptors(group, COMMAND, opened)
    if not workload:
        return {}
    pids = (group.parent / "supervisor/cgroup.procs").read_text().split()
    if len(pids) != 1 or not re.fullmatch("[1-9][0-9]*", pids[0]):
        return {}
    pid = int(pids[0])
    try:
        handle = os.pidfd_open(pid)
        opened.callback(os.close, handle)
        if (not Path(f"/proc/{pid}/exe").samefile(FAULT_LAUNCHER)
                or process_exited(handle) or process_exited(workload["workload_pidfd"])):
            return {}
    except (FileNotFoundError, ProcessLookupError):
        return {}
    return workload | {"launcher_pid": pid}


def run_control(binding, mode, pins):
    label = "identity-" + mode
    name = label + "-" + binding["run_id"][:16]
    script = ("#!/bin/sh\nset -eu\n"
              f"printf '%s\\n' {name} > /work/m5a12-live\n"
              "exec busybox sleep 6\n")
    previous = subprocess.run([*JOURNAL, "-n", "1"], check=True, capture_output=True,
                              text=True, timeout=5).stdout
    cursor = json.loads(previous)["__CURSOR"]
    with ExitStack() as opened:
        outcome = {}

        def accept(result):
            outcome.update(result)
            return failed_start(result, pins)

        # Compute the digest from the same request generator and check the actual
        # returned result, whose job ID the pinned launch client also validates.
        with job(binding, label) as argv:
            expected_digest = request_digest(Path(argv[-1]))
        if mode == GATE_EOF:
            measured = collect(binding, label, script, marker=(name + "\n").encode("ascii"),
                               sample=lambda group: observe_fault_workload(group, opened), accept=accept)
            handle = measured.pop("workload_pidfd", None)
            # The protocol holds output until started. The independent
            # workspace marker and live process prove the unreported start.
            if handle is None or not process_exited(handle, 500):
                return {}
        else:
            with job(binding, label, script, stdout=True) as (argv, output):
                if not accept(launch(argv)) or output.stat().st_size != 0:
                    return {}
            measured = {}
        unit = f'writ-job-launcher@{outcome.get("instance", "")}.service'
        if outcome.get("result_request_digest") != expected_digest or not launcher_workspace_gone(unit):
            return {}
        subprocess.run(["/usr/bin/journalctl", "--sync"], check=True, timeout=5)
        raw = subprocess.run([*JOURNAL, "--after-cursor", cursor, "--unit", unit,
                              f"_EXE={FAULT_LAUNCHER}", "_UID=0"],
                             check=True, capture_output=True, text=True, timeout=5).stdout
        evidence = refusal_evidence(raw, unit, name, mode, source_gid=pwd.getpwnam("writ").pw_gid)
        if not evidence or (measured and (measured["unit"] != unit
                or measured["launcher_pid"] != evidence["launcher_pid"]
                or measured["workload_pid"] != evidence["child_pid"])):
            return {}
        return {"job_id": name, "gate": evidence, "job_result": outcome,
                "workload": measured, "workspace_removed": True}


def job_identity_control(binding, activate_fault):
    if not re.fullmatch("[0-9a-f]{64}", binding["run_id"]):
        raise ValueError("invalid identity control attempt")
    uid = pwd.getpwnam("writ-job").pw_uid
    release = release_launcher_pins()
    if not release or not SLICE.is_dir() or job_processes(uid):
        return {}
    observations = {}
    for mode in ("skip-setgroups", GATE_EOF):
        with activate_fault(mode) as pins:
            observed = run_control(binding, mode, pins)
            if not observed or job_processes(uid):
                return {}
            observations[mode] = observed
    with job(binding, "identity-restored") as argv:
        restored = launch(argv)
    if (not successful(restored) or restored.get("hello_build") != "release"
            or restored.get("peer_uid") != "0"
            or any(restored.get(field) != value for field, value in release.items())
            or not launcher_workspace_gone(f'writ-job-launcher@{restored.get("instance", "")}.service')
            or job_processes(uid)):
        return {}
    return observations | {"restoration": restored}
