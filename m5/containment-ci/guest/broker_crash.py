"""Observe production runner interruption and recovery in the qualification VM."""
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import signal
import sqlite3
import stat
import subprocess
import tempfile
import time

from launcher_checks import JOBS, RUN_ROOT, SLICE, UNIT, job_canary, populated
from launcher_measure import child_identities, process_exited, service_pid
from runner_client import MAX_CONTROL, frame, json_object

SERVICE_CONFIG = Path("/etc/writ/service.json")
CLIENT = "/opt/writ-ci/guest/runner_client.py"
CANARY = b"writ-production-broker-interrupt-v1\n"
GUEST = Path("/etc/writ-disposable-vm")
SCENARIO = Path("/etc/writ/broker-qualification.json")
JOURNAL = ["/usr/bin/journalctl", "--no-pager", "-q"]
LAUNCHERS = "writ-job-launcher@*.service"


def command(argv, *, timeout=15, **options):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, **options)


def client_args(*args):
    return ["/usr/sbin/runuser", "-u", "writ-agent", "--", "/usr/bin/python3", "-EBs", CLIENT, *args]


def rpc(*args):
    result = command(client_args(*args), timeout=40)
    if result.returncode not in (0, 1):
        raise ValueError("production runner transport failed")
    return json_object(result.stdout.encode())


def eventually(observe, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = observe()
        if result:
            return result
        time.sleep(0.05)
    raise ValueError("timed out waiting for production broker evidence")


def scoped_idempotency_key(uid, tenant, project, client_key):
    scope = {"contract": "writ-idempotency-scope/1", "os_principal": f"uid:{uid}",
             "tenant_id": tenant, "project_id": project, "client_key": client_key}
    payload = json.dumps(scope, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def read_db(path):
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)


def ledger_evidence(ledger, tenant, key):
    with closing(read_db(ledger)) as connection:
        connection.execute("BEGIN")
        receipt = connection.execute("""
            SELECT p.permit_number, r.fingerprint, r.status
              FROM receipts AS r JOIN receipt_permits AS p USING (tenant_id, idempotency_key)
             WHERE r.tenant_id = ? AND r.idempotency_key = ?
        """, (tenant, key)).fetchone()
        if receipt is None:
            return None
        events = connection.execute("""
            SELECT status, cause FROM receipt_events
             WHERE tenant_id = ? AND idempotency_key = ? ORDER BY seq
        """, (tenant, key)).fetchall()
        counter, = connection.execute(
            "SELECT value FROM counters WHERE name = 'next_permit'"
        ).fetchone()
    return receipt, events, counter


def runner_evidence(runner, permit):
    with closing(read_db(runner)) as connection:
        connection.execute("BEGIN")
        run = connection.execute("""
            SELECT tenant_id, idempotency_key, request_fingerprint, state, diagnostic
              FROM runs WHERE permit_id = ?
        """, (permit,)).fetchone()
        attestations = connection.execute("""
            SELECT tenant_id, project_id, attestation_id FROM attestations WHERE permit_id = ?
        """, (permit,)).fetchall()
    return run, attestations


def journal_cursor():
    output = command(JOURNAL + ["-n", "1", "--show-cursor", "-o", "cat"], check=True).stdout
    cursor = output.partition("\n-- cursor: ")[2].strip()
    if not cursor or "\n" in cursor:
        raise ValueError("missing journal cursor")
    return cursor


def unit_log(cursor, unit=LAUNCHERS, pid=None):
    command(JOURNAL + ["--sync"], check=True)
    filters = [] if pid is None else [f"_PID={pid}"]
    return command(
        JOURNAL + ["--after-cursor", cursor, "-o", "cat", "-u", unit, *filters], check=True,
    ).stdout.splitlines()


def active_job(permit, cursor):
    source = RUN_ROOT / ("run-" + permit)
    if not source.is_dir() or source.is_symlink():
        return None
    for group in SLICE.glob("writ-job-launcher@*.service"):
        identity = UNIT.fullmatch(group.name)
        if identity is None:
            raise ValueError("invalid launcher unit identity")
        workspace = JOBS / ("job-" + identity[1])
        if not populated(group / "job") or not job_canary(workspace, CANARY):
            continue
        prefix = f"writ-job-launcher: pre-gate verified: job {permit} direct "
        log = [line for line in unit_log(cursor, group.name) if line.startswith(prefix)]
        if len(log) != 1:
            continue
        match = re.fullmatch(re.escape(prefix) + r"([0-9]+) sandbox child ([0-9]+)", log[0])
        if match and all(int(pid) in child_identities(group / "job") for pid in match.groups()):
            return group, workspace, source, tuple(map(int, match.groups()))
    return None


def verify_guest():
    info = GUEST.lstat()
    if (os.geteuid() != 0 or not GUEST.is_file() or GUEST.is_symlink()
            or info.st_uid != 0 or info.st_mode & 0o022
            or GUEST.read_bytes() != b"writ-disposable-vm/1\nname=writ-m5a12-qualification\n"
            or sorted(p.name for p in Path("/sys/class/net").iterdir()) != ["lo"]):
        raise ValueError("production crash requires the dedicated offline guest")
    command(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True)


def verify_interruption(tenant, project, original, successor, run_id):
    """Use protected proposals and the ordinary peer-bound route for both admissions."""
    verify_guest()
    client_keys = [proposal["idempotency_key"] for proposal in (original, successor)]
    uid = pwd.getpwnam("writ-agent").pw_uid
    config = read_protected_json(SERVICE_CONFIG)
    bindings = [b for b in config.get("host_bindings", []) if b.get("uid") == uid]
    if (len(bindings) != 1 or bindings[0].get("tenant_id") != tenant
            or bindings[0].get("project_id") != project or not config.get("runner")
            or config.get("sockets", {}).get("host") != "/run/writ/host.sock"
            or config.get("containment", {}).get("run_root") != str(RUN_ROOT)):
        raise ValueError("production runner configuration differs from the crash scenario")
    ledger = Path(config["ledger"])
    if not ledger.is_absolute() or not ledger.is_relative_to("/var/lib/writ") or ".." in ledger.parts:
        raise ValueError("unexpected production ledger path")
    runner = ledger.with_name("runner.db")
    keys = [scoped_idempotency_key(uid, tenant, project, key) for key in client_keys]
    if (keys[0] == keys[1] or any(ledger_evidence(ledger, tenant, key) for key in keys)
            or not SLICE.is_dir() or not JOBS.is_dir()
            or any(SLICE.glob("writ-job-launcher@*.service")) or any(JOBS.glob("job-*"))
            or any(RUN_ROOT.iterdir())):
        raise ValueError("broker interruption requires fresh admissions and an idle launcher")
    pid = service_pid()
    if pid is None:
        raise ValueError("production broker is absent")
    cursor = journal_cursor()
    with ExitStack() as resources, tempfile.TemporaryDirectory(prefix="writ-broker-crash-", dir="/run") as directory:
        directory = Path(directory)
        directory.chmod(0o755)
        proposals = []
        for name, proposal in zip(("original", "successor"), (original, successor)):
            path = directory / name
            frame({"op": "effect.request", "proposal": proposal})
            path.write_text(json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
            path.chmod(0o644)
            proposals.append(path)

        broker = os.pidfd_open(pid)
        resources.callback(os.close, broker)
        if process_exited(broker) or service_pid() != pid:
            raise ValueError("broker changed before production admission")
        with subprocess.Popen(client_args("execute", proposals[0]), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as client:
            try:
                def started():
                    if client.poll() is not None or process_exited(broker):
                        raise ValueError("broker or client exited before workload observation")
                    observed = ledger_evidence(ledger, tenant, keys[0])
                    if observed is None:
                        return None
                    receipt, history, counter = observed
                    number, fingerprint, status = receipt
                    permit = f"permit-{number}"
                    expected = (tenant, keys[0], fingerprint, "started", None)
                    if (status != "dispatched" or counter != number
                            or history != [("reserved", "reserve"), ("dispatched", "dispatch")]
                            or runner_evidence(runner, permit) != (expected, [])):
                        return None
                    job = active_job(permit, cursor)
                    if job:
                        return permit, observed, expected, job
                    return None

                permit, before, expected, (group, workspace, source, pids) = eventually(started)
                workload = []
                for child in pids:
                    descriptor = os.pidfd_open(child)
                    resources.callback(os.close, descriptor)
                    workload.append(descriptor)
                if (active_job(permit, cursor) != (group, workspace, source, pids)
                        or any(process_exited(fd) for fd in workload) or service_pid() != pid
                        or process_exited(broker) or client.poll() is not None):
                    raise ValueError("broker or workload changed before interruption")
                signal.pidfd_send_signal(broker, signal.SIGKILL)
                if not process_exited(broker, 5000):
                    raise ValueError("original broker process survived SIGKILL")
                stdout, _ = client.communicate(timeout=10)
                if client.returncode != 2 or stdout:
                    raise ValueError("interrupted client unexpectedly received an RPC outcome")
            finally:
                if client.poll() is None:
                    client.kill()

        marker = f"writ-job-launcher: connection lost: verified cleanup for job {permit}"
        eventually(lambda: all(process_exited(fd) for fd in workload)
                   and not group.exists() and not os.path.lexists(workspace)
                   and unit_log(cursor, group.name).count(marker) == 1)
        restarted = eventually(lambda: current if (current := service_pid()) and current != pid else None)
        status = {"ok": True, "status": "unknown_reconcile"}
        sweep = f'writ-serviced: start sweep: jobs populated Some(false), removed ["run-{permit}"], kept []'
        if (rpc("status", client_keys[0]) != status or os.path.lexists(source)
                or unit_log(cursor, "writ.service", restarted).count(sweep) != 1):
            raise ValueError("restarted broker did not reconcile and sweep the interrupted run")
        after = ledger_evidence(ledger, tenant, keys[0])
        wanted = ((before[0][0], before[0][1], "unknown_reconcile"),
                  before[1] + [("unknown_reconcile", "reconcile")], before[2])
        if after != wanted or runner_evidence(runner, permit) != (expected, []):
            raise ValueError("interrupted receipt or consuming start changed unexpectedly")

        retry_cursor = journal_cursor()
        retry = rpc("execute", proposals[0])
        if (retry.get("ok") is not False
                or retry.get("error") not in {"IDEMPOTENCY_CONFLICT", "RECONCILIATION_REQUIRED"}
                or rpc("status", client_keys[0]) != status or ledger_evidence(ledger, tenant, keys[0]) != after
                or runner_evidence(runner, permit) != (expected, [])
                or unit_log(retry_cursor) or any(SLICE.glob("writ-job-launcher@*.service"))
                or any(JOBS.glob("job-*")) or os.path.lexists(source)):
            raise ValueError("interrupted admission was not rejected without redispatch")

        successor_cursor = journal_cursor()
        if rpc("execute", proposals[1]) != {"ok": True, "result": "effect_completed", "replayed": False}:
            raise ValueError("fresh successor had no successful production execution")
        if rpc("status", client_keys[1]) != {"ok": True, "status": "observed_success"}:
            raise ValueError("fresh successor lacks its durable success receipt")
        evidence = ledger_evidence(ledger, tenant, keys[1])
        if evidence is None:
            raise ValueError("fresh successor has no permit binding")
        receipt, history, counter = evidence
        next_permit = f"permit-{receipt[0]}"
        run, attestations = runner_evidence(runner, next_permit)
        eventually(lambda: not any(SLICE.glob("writ-job-launcher@*.service"))
                   and not any(JOBS.glob("job-*")))
        successor_marker = f"writ-job-launcher: pre-gate verified: job {next_permit} direct "
        if (receipt[2] != "observed_success" or receipt[0] != before[2] + 1 or counter != receipt[0]
                or history != [("reserved", "reserve"), ("dispatched", "dispatch"),
                               ("observed_success", "observe")]
                or run != (tenant, keys[1], receipt[1], "applied", None)
                or len(attestations) != 1 or attestations[0][:2] != (tenant, project)
                or service_pid() != restarted or rpc("status", client_keys[0]) != status
                or ledger_evidence(ledger, tenant, keys[0])[:2] != after[:2]
                or runner_evidence(runner, permit) != (expected, [])
                or os.path.lexists(source)
                or os.path.lexists(RUN_ROOT / ("run-" + next_permit))
                or sum(line.startswith(successor_marker) for line in unit_log(successor_cursor)) != 1):
            raise ValueError("fresh successor evidence or original durable binding is inconsistent")
    return {"run_id": run_id, "original_broker_pid": pid, "restarted_broker_pid": restarted,
            "original_permit": permit, "original_receipt": keys[0], "workload_pids": pids,
            "original_outcome": status["status"], "replay_refusal": retry["error"],
            "launcher_unit": group.name, "successor_permit": next_permit,
            "successor_receipt": keys[1], "successor_attestation": attestations[0][2]}


def read_protected_json(path):
    for parent in path.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("broker qualification configuration has unsafe ancestry")
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or info.st_nlink != 1 or info.st_size > MAX_CONTROL):
            raise ValueError("broker qualification configuration is not a protected file")
        payload = stream.read(MAX_CONTROL + 1)
    if len(payload) != info.st_size:
        raise ValueError("broker qualification configuration changed during read")
    return json_object(payload)


def read_scenario(raw=None):
    scenario = read_protected_json(SCENARIO) if raw is None else json_object(raw)
    if (set(scenario) != {"contract", "tenant_id", "project_id", "original", "successor"}
            or scenario["contract"] != "writ-broker-qualification/1"):
        raise ValueError("invalid broker qualification configuration")
    for field in ("tenant_id", "project_id"):
        if not isinstance(scenario[field], str) or not scenario[field]:
            raise ValueError("invalid broker qualification scope")
    for label in ("original", "successor"):
        proposal = scenario[label]
        if (type(proposal) is not dict or not isinstance(proposal.get("idempotency_key"), str)
                or not 0 < len(proposal["idempotency_key"].encode()) <= 200):
            raise ValueError("invalid broker qualification proposal")
    return scenario


def observe_broker_crash(binding):
    try:
        scenario = read_scenario()
        evidence = verify_interruption(
            scenario["tenant_id"], scenario["project_id"], scenario["original"], scenario["successor"],
            binding["run_id"],
        )
        return {**evidence, "source_sha": binding["source_sha"]}
    except (OSError, KeyError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"Production broker crash unavailable: {error}", flush=True)
        return None
