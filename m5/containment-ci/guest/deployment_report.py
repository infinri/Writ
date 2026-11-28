"""Prepare the J-9 deployment proof from measured pairs and live static facts."""
import hashlib
import os
import pwd
from pathlib import Path
import stat
import subprocess
import time

from broker_crash import SCENARIO, read_scenario
from launcher_measure import service_pid
from reference_observe import confirm_guest

from gate_evidence import check_binding, encode, parse

SERVICED = "/usr/local/libexec/writ/writ-serviced"
ACTIVE_CONFIG = Path("/etc/writ/service.json")
TEMPLATE = ACTIVE_CONFIG.with_name("service.governed.json")
CANDIDATE = ACTIVE_CONFIG.with_name("service.governed.pinned.json")
BACKUP = ACTIVE_CONFIG.with_name("service.unverified.json")
REPORT = ACTIVE_CONFIG.with_name("readiness.governed.json")
PROVISION = ACTIVE_CONFIG.with_name("runner-provision.json")
REGISTRY = ACTIVE_CONFIG.with_name("runner-commands.json")
EXPECTED_PAIRS = frozenset({
    "P-USERNS", "P-AGENT-USERNS", "P-FS", "P-NET", "P-PID", "P-CGROUP",
    "P-KILL", "P-LIMITS", "P-FD", "P-OPENAT2", "P-RENAME", "P-FS-TYPE",
    "P-ACL", "P-HARDLINK", "P-PEERCRED", "P-AGENT-DENY", "P-NO-SECRET",
    "P-AGENT-DESKTOP", "P-JOB-IDENTITY", "P-JOB-DENY", "P-LAUNCHER-ADMIT",
    "P-JOB-SERIAL",
})
FAULTS = frozenset({
    "LAUNCHER-PREREQUISITE-REFUSAL", "SUPERVISOR-CRASH", "BROKER-CRASH",
    "RUNTIME-PIN-REFUSAL",
})
CASES = frozenset(f"{probe}-{suffix}" for probe in EXPECTED_PAIRS for suffix in ("POSITIVE", "CONTROL"))


def verify_cases(binding, manifest_bytes, results):
    check_binding(binding)
    if hashlib.sha256(manifest_bytes).hexdigest() != binding["manifest_sha256"]:
        raise ValueError("deployment manifest differs from admission")
    names = parse(manifest_bytes)
    if not isinstance(names, list) or len(names) != len(CASES | FAULTS) or set(names) != CASES | FAULTS:
        raise ValueError("deployment manifest does not contain all required cases")
    passed = {
        name for name, row in results.items()
        if isinstance(row, dict) and set(row) == {"outcome", "exit_code"}
        and row["outcome"] == "pass" and type(row["exit_code"]) is int and row["exit_code"] == 0
    }
    if missing := CASES - passed:
        raise ValueError("deployment lacks measured cases: " + ", ".join(sorted(missing)))


def build_report(binding, manifest_bytes, results, static_facts, *, protected_inputs=None):
    """Assemble a proof only after the authorization-bound probe matrix passed."""
    verify_cases(binding, manifest_bytes, results)
    if (not isinstance(static_facts, dict) or set(static_facts) != {"contract", "facts"}
            or static_facts["contract"] != "writ-static-facts/1"
            or not isinstance(static_facts["facts"], dict) or not static_facts["facts"]
            or not all(isinstance(value, str) for value in static_facts["facts"].values())):
        raise ValueError("invalid live static facts")

    report = {
        "contract": "writ-readiness/1",
        "governed_ready": True,
        "blocking": [],
        "probes": [
            {"id": name, "status": "ok", "measured_cases": [
                name + "-POSITIVE", name + "-CONTROL",
            ]}
            for name in sorted(EXPECTED_PAIRS)
        ],
        "static_facts": static_facts,
        "qualification_binding": binding,
    }
    if protected_inputs is not None:
        report["protected_input_sha256"] = {
            str(path): hashlib.sha256(raw).hexdigest() for path, raw in protected_inputs.items()
        }
    return encode(report)


def read_control_file(config):
    if not config.is_absolute() or ".." in config.parts:
        raise ValueError("service configuration must be an absolute protected path")
    for parent in config.parents:
        info = parent.lstat()
        if info.st_uid != 0 or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
            raise ValueError("unsafe service configuration ancestry")
    fd = os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
                or info.st_nlink != 1 or info.st_size > 65536):
            raise ValueError("unsafe or oversized protected input")
        raw = source.read(65537)
        after = os.fstat(source.fileno())
        if (len(raw) != info.st_size or after.st_size != info.st_size
                or after.st_mtime_ns != info.st_mtime_ns or after.st_ctime_ns != info.st_ctime_ns):
            raise ValueError("protected input changed during read")
        return raw


def observe_static_facts(config):
    """Use the service's own options parser and fact observer under its uid."""
    parse(read_control_file(config))
    result = subprocess.run(
        ["/usr/sbin/runuser", "-u", "writ", "--", SERVICED,
         "--print-static-facts", "--config", config],
        check=True, timeout=45, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return parse(result.stdout)


def write_report(path, raw, *, gid):
    """Install an exclusive root-controlled file and return its service digest."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("report must use an absolute protected path")
    for parent in path.parents:
        info = parent.lstat()
        if info.st_uid != 0 or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
            raise ValueError("unsafe report ancestry")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(raw)
        output.flush()
        os.fchown(output.fileno(), 0, gid)
        os.fchmod(output.fileno(), 0o640)
        os.fsync(output.fileno())
    sync_directory(path.parent)
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def command(argv, timeout=45):
    return subprocess.run(argv, check=True, timeout=timeout, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def expect_governed(previous_pid):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        pid = service_pid()
        if pid and pid != previous_pid:
            output = command(["/usr/bin/journalctl", "--quiet", "--no-pager", "--output=cat",
                              "_SYSTEMD_UNIT=writ.service", f"_PID={pid}"], timeout=5)
            if b"writ-serviced: serving (governed)" in output.splitlines() and service_pid() == pid:
                return
        time.sleep(0.1)
    raise ValueError("candidate did not announce governed service readiness")


def check_fresh_store(path, service):
    if (not path.is_absolute() or ".." in path.parts
            or not path.is_relative_to("/var/lib/writ")):
        raise ValueError("candidate store must be inside the protected service state directory")
    for parent in path.parents:
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, service.pw_uid}
                or info.st_mode & 0o022
                or any(name in {"system.posix_acl_access", "system.posix_acl_default"}
                       for name in os.listxattr(parent, follow_symlinks=False))):
            raise ValueError(f"unsafe candidate store ancestry: {parent}")
    info = path.parent.lstat()
    if info.st_uid != service.pw_uid or info.st_gid != service.pw_gid or info.st_mode & 0o077:
        raise ValueError("candidate store requires a private service-owned directory")
    for suffix in ("", ".owner", "-journal", "-wal", "-shm"):
        if os.path.lexists(str(path) + suffix):
            raise ValueError("candidate store or sidecar exists")


def check_broker_inputs(config, provision, scenario):
    """Refuse mismatched protected qualification inputs before changing service state."""
    try:
        scope = provision["tenant_id"], provision["project_id"]
        workflow = provision["workflow"]
        tenant, project = scope
        bound = any((row["tenant_id"], row["project_id"]) == scope
                    for row in config["host_bindings"])
        criteria = {row["criterion_id"] for row in provision["requirements"]["criteria"]
                    if row["required_class"] == "mechanical"}
        evaluators = {row["evaluator_id"]: row for row in provision["evaluators"]}
        if ((scenario["tenant_id"], scenario["project_id"]) != scope or not bound
                or type(provision["initial_revision"]) is not int or provision["initial_revision"] != 0):
            raise ValueError("broker qualification scope or revision disagrees with provisioning")
        keys = set()
        commands = set()
        for label in ("original", "successor"):
            proposal = scenario[label]
            keys.add(proposal["idempotency_key"])
            action = proposal["action"]
            attrs = action["attributes"]
            criterion = attrs["criterion_id"]
            evaluator = evaluators.get(attrs["evaluator_id"])
            if (action["kind"] != "runner.evaluate" or action["requested_capabilities"] != []
                    or action["resource"]["canonical_resource_id"] != f"workflow:{tenant}/{project}/{workflow['id']}"
                    or attrs["workflow_id"] != workflow["id"] or attrs["from_state"] != workflow["initial_state"]
                    or attrs["to_state"] == attrs["from_state"]
                    or type(proposal["expected_state_revision"]) is not int
                    or proposal["expected_state_revision"] != provision["initial_revision"]
                    or criterion not in criteria or evaluator is None or criterion not in evaluator["criteria"]):
                raise ValueError(f"broker qualification {label} disagrees with provisioning")
            commands.add(evaluator["command"]["command_id"])
        if len(keys) != 2:
            raise ValueError("broker qualification requires distinct idempotency keys")
        if len(commands) != 2:
            raise ValueError("broker qualification requires distinct commands")
    except (KeyError, TypeError) as error:
        raise ValueError("invalid protected broker qualification inputs") from error


def prepare_governed_runner(binding, manifest_bytes, results):
    """Initialize and activate the protected candidate for the live crash case."""
    verify_cases(binding, manifest_bytes, results)
    confirm_guest()
    previous_pid = service_pid()
    if previous_pid is None:
        raise ValueError("the advisory service is unavailable")
    advisory_bytes = read_control_file(ACTIVE_CONFIG)
    advisory = parse(advisory_bytes)
    template_bytes = read_control_file(TEMPLATE)
    config = parse(template_bytes)
    if not isinstance(advisory, dict) or not isinstance(config, dict):
        raise ValueError("invalid service configuration object")
    deployment = config.get("deployment")
    if ("runner" in advisory or "runner" not in config or not isinstance(deployment, dict)
            or deployment.get("report") != str(REPORT)):
        raise ValueError("expected an advisory installation and a protected governed candidate")
    # Do not move the existing installation's authority or stores.
    for field in ("service", "identities", "host_bindings", "admin_uids", "sockets", "keys",
                  "containment", "approval", "shutdown"):
        if field in advisory or field in config:
            if advisory.get(field) != config.get(field):
                raise ValueError(f"governed candidate changes {field}")
    if any(not isinstance(config.get(field), str) for field in ("ledger", "snapshots")):
        raise ValueError("candidate requires ledger and snapshot store paths")
    if not isinstance(config.get("runner"), str):
        raise ValueError("candidate requires a protected runner-settings path")
    inputs = {TEMPLATE: template_bytes}
    for path in (PROVISION, SCENARIO, REGISTRY, Path(config["runner"])):
        if path in inputs or path in (ACTIVE_CONFIG, REPORT, CANDIDATE, BACKUP):
            raise ValueError("governed candidate reuses a protected input path")
        inputs[path] = read_control_file(path)
    check_broker_inputs(config, parse(inputs[PROVISION]), read_scenario(inputs[SCENARIO]))
    service = pwd.getpwnam("writ")
    stores = (Path(config["ledger"]), Path(config["snapshots"]), Path(config["ledger"]).with_name("runner.db"))
    if len(set(stores)) != len(stores):
        raise ValueError("candidate stores reuse the same file")
    for store in stores:
        check_fresh_store(store, service)
    gid = service.pw_gid
    static = observe_static_facts(TEMPLATE)
    report = build_report(binding, manifest_bytes, results, static, protected_inputs=inputs)
    config["deployment"]["report_digest"] = write_report(REPORT, report, gid=gid)
    write_report(CANDIDATE, encode(config), gid=gid)
    write_report(BACKUP, advisory_bytes, gid=gid)

    # The public service endpoints remain advisory while the independent,
    # create-new candidate stores are initialized and audited by writ-serviced.
    command(["/usr/sbin/runuser", "-u", "writ", "--", SERVICED,
             "--init-runner", PROVISION, "--config", CANDIDATE], timeout=60)
    if any(read_control_file(path) != raw for path, raw in inputs.items()):
        raise ValueError("protected broker qualification input changed during initialization")
    sockets = ["writ-host.socket", "writ-admin.socket"]
    if "approval" in advisory:
        sockets.append("writ-approval.socket")
    stop = ["/usr/bin/systemctl", "stop", "writ.service", *sockets]
    replaced = False
    try:
        command(stop)
        os.replace(CANDIDATE, ACTIVE_CONFIG)
        replaced = True
        sync_directory(ACTIVE_CONFIG.parent)
        command(["/usr/bin/systemctl", "start", "writ.service"])
        expect_governed(previous_pid)
    except (OSError, ValueError, subprocess.SubprocessError):
        if replaced:
            command(stop)
            restore = ACTIVE_CONFIG.with_name(".service.unverified.restore")
            write_report(restore, advisory_bytes, gid=gid)
            os.replace(restore, ACTIVE_CONFIG)
            sync_directory(ACTIVE_CONFIG.parent)
        command(["/usr/bin/systemctl", "start", "writ.service"])
        raise
    return report
