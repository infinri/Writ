"""Compare credential decisions on the same disposable fault launcher endpoint."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import pwd
import re
import tempfile

from launcher_admission import (EMPTY, JOURNAL, PREFIX, capture, job_root_events,
                                request_case, socket_metadata, stable_inventory, watch_jobs_root)
from launcher_checks import CONFIG, SLICE, SOCKET, UNIT, check_config, report


@contextmanager
def peer_socket_access(agent):
    endpoint = Path(SOCKET)
    parent = endpoint.parent
    group = pwd.getpwnam("writ").pw_gid
    members = {entry.pw_uid for entry in pwd.getpwall()
               if agent.pw_gid in os.getgrouplist(entry.pw_name, entry.pw_gid)}
    if agent.pw_gid in {0, group} or members != {agent.pw_uid}:
        raise ValueError("admission comparison requires the agent's dedicated primary group")
    baseline = socket_metadata(group)
    try:
        os.chown(parent, 0, agent.pw_gid, follow_symlinks=False)
        os.chown(endpoint, 0, agent.pw_gid, follow_symlinks=False)
        active = socket_metadata(agent.pw_gid)
        if active != baseline | {"socket_gid": agent.pw_gid}:
            raise ValueError("launcher socket changed beyond its dedicated group")
        yield active
    finally:
        try:
            os.chown(endpoint, 0, group, follow_symlinks=False)
        finally:
            os.chown(parent, 0, group, follow_symlinks=False)
        if socket_metadata(group) != baseline:
            raise ValueError("launcher socket group restoration failed")


def admission_case(binding, fault_path, pins, agent, job_uid, *, altered):
    if stable_inventory(job_uid) != EMPTY:
        raise ValueError("jobs inventory is not empty before admission control")
    with watch_jobs_root() as watch, peer_socket_access(agent) as access:
        with request_case(binding, "unknown_profile", {}) as argv:
            if argv[0:4] != ["/usr/sbin/runuser", "-u", "writ", "--"]:
                raise ValueError("unexpected qualification client invocation")
            argv[2] = agent.pw_name
            cursor = json.loads(capture([*JOURNAL, "-n", "1"]))["__CURSOR"]
            result = report(capture(argv))
            capture(["/usr/bin/journalctl", "--sync"])
            journal = capture([*JOURNAL, "--after-cursor", cursor, f"_EXE={fault_path}", "_UID=0"])
        events = job_root_events(*watch)
        after = stable_inventory(job_uid)
    if events or after != EMPTY:
        raise ValueError("an admission comparison created job state")
    observed = exact_comparison(result, journal, fault_path, pins, agent.pw_uid, altered=altered)
    return observed | {"socket_access": access, "socket_group_restored": True} if observed else {}


def exact_comparison(result, journal, fault_path, pins, agent_uid, *, altered):
    expected = ("1", "0", "0", "closed")
    reason = f"peer uid {agent_uid} refused"
    if altered:
        expected = ("1", "0", "1", "refused:LAUNCH_PROFILE_UNKNOWN")
        reason = "refused LAUNCH_PROFILE_UNKNOWN"
    if tuple(result.get(key) for key in ("connected", "started", "hello", "outcome")) != expected:
        return {}
    if result.get("peer_uid") != "0":
        return {}
    if altered and (result.get("hello_build") != "test-faults"
                    or any(result.get(key) != value for key, value in pins.items())):
        return {}
    entries = [json.loads(line) for line in journal.splitlines()]
    if len(entries) != 1:
        return {}
    entry = entries[0]
    unit = entry.get("_SYSTEMD_UNIT", "")
    instance = UNIT.fullmatch(unit)
    if (not instance or (altered and instance[1] != result.get("instance"))
            or entry.get("_EXE") != str(fault_path) or entry.get("_UID") != "0"
            or entry.get("_SYSTEMD_CGROUP") != "/" + str(SLICE.relative_to("/sys/fs/cgroup")) + "/" + unit
            or not re.fullmatch(r"[0-9a-f]{32}", entry.get("_SYSTEMD_INVOCATION_ID", ""))
            or not re.fullmatch(r"[1-9][0-9]*", entry.get("_PID", ""))
            or entry.get("MESSAGE") != PREFIX + reason):
        return {}
    launcher = {key: entry[key] for key in ("_SYSTEMD_UNIT", "_SYSTEMD_CGROUP", "_SYSTEMD_INVOCATION_ID",
                                            "_PID", "_UID", "_EXE", "MESSAGE")}
    return {"client": result, "launcher": launcher, "before": EMPTY, "after": EMPTY, "jobs_root_events": []}


def observe_admission_control(binding, *, activate, fault_artifact_dir):
    check_config()
    original = CONFIG.read_bytes()
    data = json.loads(original)
    agent = pwd.getpwnam("writ-agent")
    job = pwd.getpwnam("writ-job")
    if (data["writ_uid"] != pwd.getpwnam("writ").pw_uid
            or agent.pw_uid in {0, 65534, data["writ_uid"], data["job_uid"], job.pw_uid}
            or "qualification-unsupported" in {item["id"] for item in data["runtime_profiles"]}):
        raise ValueError("unexpected launcher admission control prerequisites")
    fault_path = fault_artifact_dir / "writ-job-launcher"
    with activate("admit-baseline") as pins:
        before = admission_case(binding, fault_path, pins, agent, job.pw_uid, altered=False)
    with tempfile.NamedTemporaryFile(mode="w", dir=fault_artifact_dir, prefix="admission-") as config:
        json.dump(data | {"writ_uid": agent.pw_uid}, config)
        config.flush()
        with activate("admit-agent", config=Path(config.name)) as pins:
            changed = admission_case(binding, fault_path, pins, agent, job.pw_uid, altered=True)
    with activate("admit-baseline") as pins:
        restored = admission_case(binding, fault_path, pins, agent, job.pw_uid, altered=False)
    if not before or not changed or not restored or CONFIG.read_bytes() != original:
        return {}
    if len({case["launcher"]["_SYSTEMD_INVOCATION_ID"] for case in (before, changed, restored)}) != 3:
        return {}
    return {"peer_uid": agent.pw_uid, "baseline": before, "changed": changed, "restored": restored}
