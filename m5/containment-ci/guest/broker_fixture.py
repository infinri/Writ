"""Prepare synthetic governed inputs in the offline M5a-12 build guest."""

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import pwd
import re
import secrets
import subprocess
import tempfile

from broker_crash import CANARY, SCENARIO, read_scenario
from deployment_report import (
    ACTIVE_CONFIG, PROVISION, REGISTRY, REPORT, SERVICED, TEMPLATE,
    check_broker_inputs, check_fresh_store, read_control_file, sync_directory, write_report,
)
from gate_evidence import encode
from launcher_checks import JOBS, SLICE
from reference_observe import confirm_guest
from runner_client import json_object

SETTINGS = Path("/etc/writ/runner-settings.json")
STATE = Path("/var/lib/writ/governed-qualification")
KEY_NAME = "qualification-1"
KEY_DIR = Path("/var/lib/writ/keys")
LAUNCH_CONFIG = Path("/etc/writ-launcher/launcher.json")
WORKFLOW = "broker-qualification"
CRITERION = "canary"
INITIAL_STATE = "verifying"
TARGET_STATE = "accepted"
RUNTIME = "busybox"
HELLO_DISK_PINS = {
    "launcher_digest": Path("/usr/local/libexec/writ/writ-job-launcher"),
    "exec_digest": Path("/usr/local/libexec/writ/writ-cgroup-exec"),
    "bwrap_digest": Path("/usr/local/libexec/writ/bwrap"),
    "apparmor_profile_digest": Path("/etc/apparmor.d/writ-bwrap"),
}
HELLO_DIGESTS = {*HELLO_DISK_PINS, "bwrap_profile_digest", "maxima_digest"}
SYSCTLS = (
    "kernel.apparmor_restrict_unprivileged_userns",
    "kernel.apparmor_restrict_unprivileged_unconfined", "user.max_user_namespaces",
    "kernel.yama.ptrace_scope", "fs.protected_symlinks", "fs.protected_hardlinks",
    "fs.suid_dumpable", "kernel.core_pattern", "net.ipv4.ip_unprivileged_port_start",
)
JOB_LIMITS = {
    "wall_time_ms": 20_000, "memory_max_bytes": 64 * 1024**2, "pids_max": 16,
    "cpu_max_quota_us": 50_000, "cpu_max_period_us": 100_000,
    "output_max_bytes": 4096, "input_max_bytes": 65_536, "file_size_max_bytes": 65_536,
    "nofile_max": 32, "sigpending_max": 32,
}

# Run as the actual authorized launcher client. The script only reads a hello
# frame from the ordinary root-owned launcher socket, then closes the connection.
READ_HELLO = """
import socket
import struct
import sys

with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(3)
    client.connect("/run/writ-launcher/launch.sock")
    peer = struct.Struct("3i")
    _, uid, _ = peer.unpack(client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, peer.size))
    if uid != 0:
        raise SystemExit("launcher peer UID differs from root")
    with client.makefile("rb") as stream:
        size, kind = struct.unpack(">IB", stream.read(5))
        if kind != 1 or not 0 < size <= 65536:
            raise SystemExit("invalid launcher hello frame")
        hello = stream.read(size)
        if len(hello) != size:
            raise SystemExit("incomplete launcher hello frame")
        sys.stdout.buffer.write(hello)
"""


def sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def digest(value):
    # Writ's canonical JSON digest excludes the on-disk record newline.
    return sha(encode(value).removesuffix(b"\n"))


def launcher_hello(raw, config, disk_pins):
    hello = json_object(raw)
    if (set(hello) != HELLO_DIGESTS | {"contract", "build", "runtime_profiles", "instance"}
            or hello["contract"] != "writ-launch-hello/1" or hello["build"] != "release"
            or not isinstance(hello["instance"], str) or not hello["instance"]
            or any(not isinstance(hello[field], str)
                   or not re.fullmatch(r"sha256:[0-9a-f]{64}", hello[field]) for field in HELLO_DIGESTS)
            or any(hello[field] != pin for field, pin in disk_pins.items())
            or hello["maxima_digest"] != digest({"contract": "writ-launcher-maxima/1",
                                                "maxima": config["maxima"]})):
        raise ValueError("release launcher hello disagrees with installed artifacts")
    profiles = hello["runtime_profiles"]
    if (not isinstance(profiles, list) or profiles != config["runtime_profiles"]
            or len(profiles) != 1 or not isinstance(profiles[0], dict)
            or set(profiles[0]) != {"id", "digest"} or profiles[0]["id"] != RUNTIME
            or not isinstance(profiles[0]["digest"], str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", profiles[0]["digest"])
            or any(type(config["maxima"][name]) is not int or value > config["maxima"][name]
                   for name, value in JOB_LIMITS.items())):
        raise ValueError("launcher runtime or ceilings differ from the broker fixture")
    return {**hello, "instance": ""}


def environment_digest(hello):
    return digest({
        "contract": "writ-sandbox-profile/1", "profile": "writ-launcher/1",
        "bwrap": hello["bwrap_digest"], "bwrap_profile": hello["bwrap_profile_digest"],
        "apparmor_profile": hello["apparmor_profile_digest"],
        "runtime_profile": hello["runtime_profiles"][0]["digest"], "exec": hello["exec_digest"],
        "launcher": hello["launcher_digest"], "maxima": hello["maxima_digest"],
    })


def command_digest(command):
    return digest({
        "contract": "writ-command/1", "command_id": command["command_id"],
        "program_digest": sha(command["program"].encode("utf-8")),
        "args": command["args"], "env": sorted(command["env"]),
    })


def documents(advisory, hello, agent_uid, published):
    bindings = advisory["host_bindings"]
    if ("runner" in advisory or "deployment" in advisory or len(bindings) != 1
            or bindings[0]["uid"] != agent_uid or bindings[0]["roles"] != ["agent"]
            or advisory["sockets"]["activation"] != "systemd"
            or advisory["keys"]["dir"] != str(KEY_DIR)):
        raise ValueError("expected the isolated advisory installation")
    peer = bindings[0]
    scope = {field: peer[field] for field in ("tenant_id", "project_id")}
    resource = f"workflow:{scope['tenant_id']}/{scope['project_id']}/{WORKFLOW}"
    limits = advisory.get("limits", {
        "max_connections": 64, "max_connections_per_uid": 8, "idle_seconds": 30,
        "request_seconds": 10,
    })
    paths = {str(STATE), str(KEY_DIR)}
    paths.update(str(Path(advisory["sockets"][endpoint]).parent) for endpoint in ("host", "admin"))
    static_plan = {
        "paths": sorted(paths), "sysctls": list(SYSCTLS), "own_identity": True,
        "groups": ["writ", "writ-agents", "writ-job"],
        "binaries": [SERVICED, str(LAUNCH_CONFIG), *map(str, HELLO_DISK_PINS.values())],
    }
    config = {
        **advisory, "ledger": str(STATE / "ledger.db"), "snapshots": str(STATE / "snapshots.db"),
        "limits": {**limits, "request_seconds": 30}, "runner": str(SETTINGS),
        "deployment": {"report": str(REPORT), "report_digest": "sha256:" + "0" * 64,
                       "plan": static_plan},
    }
    requirements = {
        "acceptance_policy_id": "broker-qualification", "acceptance_policy_version": "1",
        "criteria": [{"criterion_id": CRITERION, "required_class": "mechanical"}],
    }
    requirements["acceptance_policy_bundle_sha"] = digest(requirements)
    policy = {
        "contract_version": "2.0", "bundle_id": "broker-qualification", "version": "1",
        "publisher": "writ-qualification", "known_capabilities": ["runner.evaluate"],
        "trusted_principal_issuers": [peer["adapter_id"]],
        "statements": [{
            "statement_id": "broker-canaries", "effect": "permit", "action_kinds": ["runner.evaluate"],
            "tenants": [scope["tenant_id"]], "principal_roles": ["agent"],
            "resource_prefixes": [resource], "reason_code": "QUALIFICATION_CANARY",
        }],
        "workflow_protection": {
            "acceptance_policy_bundle_sha": requirements["acceptance_policy_bundle_sha"],
            "protected_to_states": [TARGET_STATE], "protected_transitions": [],
        },
    }
    settings = {
        "contract": "writ-service-runner/1", "policy": policy, "pinned_hello": hello,
        "runtime_profile": RUNTIME, "limits": JOB_LIMITS, "freshness_seconds": 60,
    }
    provision = {
        "contract": "writ-runner-provision/1", **scope,
        "workflow": {"id": WORKFLOW, "task_id": "interruption-canary", "initial_state": INITIAL_STATE},
        "requirements": requirements, "evaluators": [],
        "snapshot": {"README.txt": "Synthetic production broker interruption qualification.\n"},
        "initial_revision": 0,
    }
    scenario = {"contract": "writ-broker-qualification/1", **scope}
    registry = {"contract": "writ-runner-commands/1", "commands": []}
    for label, program in (
        ("original", "#!/bin/sh\nprintf '%s\\n' '" + CANARY.decode("ascii").rstrip("\n")
         + "' > ./m5a12-live || exit 1\n/usr/bin/sleep 60\n"),
        ("successor", "#!/bin/sh\nexit 0\n"),
    ):
        evaluator = "canary-" + label
        command = {**scope, "command_id": evaluator, "program": program, "args": [], "env": []}
        registry["commands"].append(command)
        provision["evaluators"].append({
            "contract_version": "evaluator-registry-entry/1", "evaluator_id": evaluator,
            "evaluator_version": "1.0.0", "class": "mechanical", "trust": "M",
            "implementation_digest": sha(program.encode("utf-8")),
            "environment_digest": environment_digest(hello),
            "command": {"command_id": evaluator, "command_digest": command_digest(command)},
            "attestation": {"alg": "hmac-sha256", "key_id": KEY_NAME},
            "criteria": [CRITERION], "scope": scope, "owner": "writ-qualification",
            "publisher": "writ-qualification", "published_at": published, "registry_revision": 1,
            "status": "active",
        })
        action = {
            "kind": "runner.evaluate",
            "resource": {"uri": f"writ-workflow://{WORKFLOW}", "canonical_resource_id": resource},
            "attributes": {
                "workflow_id": WORKFLOW, "from_state": INITIAL_STATE, "to_state": TARGET_STATE,
                "criterion_id": CRITERION, "evaluator_id": evaluator, "acceptance_record_id": evaluator,
            },
            "requested_capabilities": [],
        }
        action["action_digest"] = digest(action)
        scenario[label] = {
            "request_id": evaluator, "trace_id": evaluator, "idempotency_key": evaluator,
            "expected_state_revision": 0, "action": action,
        }
    return {TEMPLATE: config, SETTINGS: settings, REGISTRY: registry,
            PROVISION: provision, SCENARIO: scenario}


def utc(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def provision_key(path, service, now):
    fd, temp_name = tempfile.mkstemp(prefix=".runner-attestation.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(encode({
                "contract": "writ-key/1", "purpose": "runner-attestation",
                "key_id": f"runner-attestation/{KEY_NAME}", "not_before": utc(now),
                "not_after": utc(now + timedelta(days=90)), "material": secrets.token_hex(32),
            }))
            output.flush()
            os.fchown(output.fileno(), service.pw_uid, service.pw_gid)
            os.fchmod(output.fileno(), 0o600)
            os.fsync(output.fileno())
        # Publish exclusively, even if the key filename appeared since preflight.
        os.link(temp_name, path, follow_symlinks=False)
    finally:
        os.unlink(temp_name)
        sync_directory(path.parent)


def prepare():
    confirm_guest()
    state = subprocess.run(["/usr/bin/systemctl", "show", "writ.service",
                            "--property=ActiveState", "--value"],
                           check=True, timeout=5, stdout=subprocess.PIPE).stdout
    if (state.strip() != b"inactive" or any(SLICE.glob("writ-job-launcher@*.service"))
            or any(JOBS.glob("job-*"))):
        raise ValueError("broker fixture requires an inactive service and idle launcher in the build guest")
    service = pwd.getpwnam("writ")
    agent = pwd.getpwnam("writ-agent")
    advisory = json_object(read_control_file(ACTIVE_CONFIG))
    if advisory["service"] != {"uid": service.pw_uid, "gid": service.pw_gid}:
        raise ValueError("advisory service identity differs from the installed account")
    config = json_object(read_control_file(LAUNCH_CONFIG))
    raw = subprocess.run(["/usr/sbin/runuser", "-u", "writ", "--", "/usr/bin/python3",
                          "-I", "-c", READ_HELLO], check=True, timeout=10,
                         stdout=subprocess.PIPE, stdin=subprocess.DEVNULL).stdout
    disk = {field: sha(path.read_bytes()) for field, path in HELLO_DISK_PINS.items()}
    hello = launcher_hello(raw, config, disk)
    now = datetime.now(timezone.utc)
    files = documents(advisory, hello, agent.pw_uid, utc(now))
    check_broker_inputs(files[TEMPLATE], files[PROVISION], read_scenario(encode(files[SCENARIO])))
    key_path = KEY_DIR / f"runner-attestation_{KEY_NAME}.json"
    check_fresh_store(key_path, service)
    if KEY_DIR.stat().st_mode & 0o7777 != 0o700:
        raise ValueError("expected the original private service key directory")
    if any(os.path.lexists(path) for path in (*files, STATE)):
        raise ValueError("governed qualification inputs must be created in a fresh guest")

    STATE.mkdir(mode=0o700)
    os.chown(STATE, service.pw_uid, service.pw_gid)
    check_fresh_store(STATE / "ledger.db", service)
    sync_directory(STATE.parent)
    for path, document in files.items():
        write_report(path, encode(document), gid=service.pw_gid)
    provision_key(key_path, service, now)
    print("Prepared protected broker qualification inputs")


if __name__ == "__main__":
    prepare()
