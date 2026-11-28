"""Owner-host VM lifecycle for one admitted, networkless M5a-12 attempt."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import selectors
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time

from authority import ATTEMPT_SECONDS, absence_record
from controller import (
    CONFIG, LAUNCH_CLAIM, MANIFEST, RECEIPTS, STATE, bounded, claim_owner_launch, owner_record_path, verify_owner_launch,
    write_owner_record,
)
from fault_evidence import verify_fault_plan
from fault_package import load_package, private_directory, private_record, verify_fault_claims
from fault_publication import NAMESPACE, PACKAGE_DIR, PACKAGE_FILES, RECORD_STEM, fault_provenance
from fault_result import (
    LEDGER_NAME, child_row, fault_observation, finalize_fault_report, read_bounded, record_stopped_fault_report,
)
from gate_evidence import OBSERVATION_LIMIT, check_binding, encode, parse, validate, validate_observations
from guest_command import ROOT, command
from resolve_facts import digest

INPUTS = Path("/var/lib/writ-ci-inputs")
CGROUP = Path("/sys/fs/cgroup/system.slice")
SYSTEMCTL = "/usr/bin/systemctl"
VM_USER = "writ-ci-vm"
READER = "writ-ci-reader"
LEDGER_GROUP = "writ-ci-ledger"
STORAGE_GROUP = "writ-ci-storage"
RESULT = "/var/lib/writ-ci/result.json"
BROKER_RESULT = "/var/lib/writ-ci/broker-crash.json"
OBSERVATIONS = "/var/lib/writ-ci/observations.json"
FAULT_RESULT = "/var/lib/writ-ci/fault-report.json"
RESOURCES = ("observation-reader", "broker-reader", "fault-reader", "reader", "vm")
LIMIT = 65536
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "LIBGUESTFS_BACKEND": "direct"}


def run(argv, *, timeout=30, check=True, **kwargs):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, check=check, timeout=timeout, env=ENV, **kwargs)


def unit(run_id, resource="vm"):
    if not re.fullmatch("[a-f0-9]{64}", run_id):
        raise ValueError("invalid attempt ID")
    return f"writ-m5a12-{resource}-{run_id}.service"


def row(run_id, states):
    unit(run_id)
    ledger = STATE / "controller.sqlite"
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        item = db.execute("SELECT binding,state,deadline,evidence_sha256 FROM attempts WHERE id=?",
                          (run_id,)).fetchone()
    if not item or item[1] not in states:
        raise ValueError("attempt has no live authority for this operation")
    binding = parse(item[0])
    check_binding(binding)
    if binding["run_id"] != run_id:
        raise ValueError("ledger binding differs from attempt")
    return binding, item[2], item[3]


@contextmanager
def lifecycle_lock():
    with (ROOT / ".lifecycle.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def properties(run_id, resource="vm"):
    name = unit(run_id, resource)
    query = run([SYSTEMCTL, "show", name, "--property=LoadState,ActiveState,SubState,Description,Transient,ControlGroup,Result,ExecMainStatus"],
                capture_output=True, text=True, check=False)
    values = dict(line.split("=", 1) for line in query.stdout.splitlines())
    if values.get("LoadState") == "not-found":
        return None
    if (query.returncode or values.get("LoadState") != "loaded"
            or values.get("Description") != f"Writ M5a-12 {resource} {run_id}"
            or values.get("Transient") != "yes"
            or values.get("ControlGroup") not in {"", f"/system.slice/{name}"}):
        raise ValueError("refusing unknown unit occupying attempt namespace")
    return values


def assert_stopped(run_id, resource="vm"):
    if not CGROUP.is_dir() or not (CGROUP.parent / "cgroup.controllers").is_file():
        raise ValueError("unified cgroup v2 inventory is unavailable")
    status = properties(run_id, resource)
    if (status and status.get("ActiveState") not in {"inactive", "failed", "active"}) or (
            status and status.get("ActiveState") == "active" and status.get("SubState") != "exited"):
        raise ValueError("attempt unit is still running or its state is unknown")
    events = CGROUP / unit(run_id, resource) / "cgroup.events"
    try:
        values = dict(line.split() for line in events.read_text().splitlines())
    except FileNotFoundError:
        return
    if values.get("populated") != "0":
        raise ValueError("attempt cgroup still contains processes")


def trusted_input(path, checksum):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError(f"untrusted input metadata: {path}")
    if digest(path) != checksum:
        raise ValueError(f"approved input digest differs: {path}")
    return path


def check_archive(archive, source_sha):
    with archive.open("rb") as stream:
        embedded = subprocess.run(["/usr/bin/git", "get-tar-commit-id"], stdin=stream,
                                  capture_output=True, check=True, timeout=10, env=ENV).stdout
    if embedded.strip() != source_sha.encode("ascii"):
        raise ValueError("source archive commit differs from admission")


def share(path, mode, group=LEDGER_GROUP, *, owner=0):
    os.chown(path, owner, grp.getgrnam(group).gr_gid)
    path.chmod(mode)


def seed(work, binding, archive, *, fault_report=None, fault_plan=None):
    if fault_report is not None and fault_plan is not None:
        raise ValueError("ordinary and fault seed roles are mutually exclusive")
    guest_unit = "writ-ci-fault-qualification.service" if fault_plan is not None else "writ-ci-containment.service"
    with tempfile.TemporaryDirectory(dir=work) as directory:
        stage = Path(directory)
        (stage / "meta-data").write_text(f"instance-id: writ-ci-{binding['run_id']}\n")
        (stage / "user-data").write_text(
            "#cloud-config\nssh_pwauth: false\ndisable_root: true\n"
            f"runcmd:\n  - [/usr/bin/systemctl, start, {guest_unit}]\n")
        (stage / "binding.json").write_bytes(encode(binding))
        shutil.copyfile(archive, stage / "source.tar")
        if fault_report is not None:
            (stage / "fault-report.json").write_bytes(fault_report)
        if fault_plan is not None:
            (stage / "fault-plan.json").write_bytes(fault_plan)
        # The seed is read-only and contains no registration or publisher material.
        run(["/usr/bin/xorriso", "-as", "mkisofs", "-quiet", "-V", "cidata", "-J", "-R",
             "-o", work / "seed.iso", stage], timeout=120)
        share(work / "seed.iso", 0o640, STORAGE_GROUP)


def collect(work, run_id, deadline, *, artifact=RESULT):
    resource, limit = {
        RESULT: ("reader", LIMIT),
        BROKER_RESULT: ("broker-reader", LIMIT),
        OBSERVATIONS: ("observation-reader", OBSERVATION_LIMIT),
        FAULT_RESULT: ("fault-reader", LIMIT),
    }[artifact]
    isolated = [
        "/usr/bin/systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        f"--unit={unit(run_id, resource)}", f"--description=Writ M5a-12 {resource} {run_id}",
        f"--property=User={READER}", f"--property=SupplementaryGroups={STORAGE_GROUP}",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=PrivateNetwork=yes",
        "--property=RestrictAddressFamilies=AF_UNIX", "--property=PrivateDevices=yes",
        "--property=PrivateTmp=yes", "--property=MemoryMax=2G",
        "--property=RuntimeMaxSec=60", "--setenv=LIBGUESTFS_BACKEND=direct",
        "--setenv=LIBGUESTFS_BACKEND_SETTINGS=force_tcg",
        "/usr/bin/guestfish", "--ro", "--format=qcow2", "-a", work / "guest.qcow2", "-i",
        "download", artifact, "-",
    ]
    with subprocess.Popen(isolated, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=ENV) as reader, selectors.DefaultSelector() as ready:
        ready.register(reader.stdout, selectors.EVENT_READ)
        data = bytearray()
        end = min(time.monotonic() + 65, time.monotonic() + max(0, deadline - time.time()))
        try:
            while ready.select(max(0, end - time.monotonic())):
                block = os.read(reader.stdout.fileno(), min(4096, limit + 1 - len(data)))
                if not block:
                    if reader.wait(timeout=max(0, end - time.monotonic())):
                        raise ValueError("isolated stopped-disk reader failed")
                    return bytes(data)
                data.extend(block)
                if len(data) > limit:
                    raise ValueError("oversized stopped-disk evidence")
            raise TimeoutError("isolated stopped-disk reader exceeded deadline")
        finally:
            if reader.poll() is None:
                reader.kill()


def fsync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def signed_output(directory, name, raw, key, namespace, *, shared=False):
    signature = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", key, "-n", namespace],
        input=raw, capture_output=True, check=True, timeout=10, env=ENV).stdout
    for extension, contents in ((".sig", signature), (".json", raw)):
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write(contents)
                out.flush()
                if shared:
                    share(temp, 0o640)
                else:
                    temp.chmod(0o640)
                os.fsync(out.fileno())
                os.replace(temp, directory / (name + extension))
            finally:
                temp.unlink(missing_ok=True)
    fsync_directory(directory)


def write_private(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    fsync_directory(path.parent)


def mirror_fault_evidence(evidence, binding, result, expected_report):
    original = STATE / "fault-evidence" / binding["run_id"]
    private_directory(original)
    mirror = evidence / PACKAGE_DIR
    mirror.mkdir(mode=0o700)
    for name in PACKAGE_FILES:
        contents = private_record(original / name)
        if name == "report.json" and contents != expected_report:
            raise ValueError("fault report changed after ordinary guest seeding")
        copy = mirror / name
        write_private(copy, contents)
        share(copy, 0o640)
    share(mirror, 0o750)
    signed_output(evidence, RECORD_STEM, fault_provenance(binding, result, expected_report),
                  CONFIG / "controller-key", NAMESPACE, shared=True)


def record_result(run_id, raw, binding, *, broker_detail, observations, fault_report=None, fault_rows=None):
    evidence = STATE / "evidence" / run_id
    evidence.mkdir(mode=0o700)
    # Keep the stopped-disk bytes for diagnosis even when the matrix is incomplete.
    write_private(evidence / "stopped-disk-result.json", raw)
    fsync_directory(evidence.parent)
    measurements = observations()
    validate_observations(measurements, binding)
    write_private(evidence / "observations.json", measurements)
    result = parse(raw)
    verify_fault_claims(result, json.loads(measurements), fault_report, fault_rows or {})
    if fault_report is not None:
        write_private(evidence / "fault-report.json", fault_report)
    if (isinstance(result, dict) and isinstance(result.get("results"), dict)
            and result["results"].get("BROKER-CRASH") == {"outcome": "pass", "exit_code": 0}):
        details = broker_detail()
        observation = parse(details)
        if (not isinstance(observation, dict) or set(observation) != {"binding", "observation"}
                or encode(observation["binding"]) != encode(binding)
                or not isinstance(observation["observation"], dict)
                or observation["observation"].get("run_id") != run_id
                or details != encode(observation)):
            raise ValueError("broker observation differs from the admitted attempt")
        write_private(evidence / "broker-crash.json", details)
    validate(raw, binding, bounded(MANIFEST))
    row(run_id, {"running"})
    if fault_report is None:
        raise ValueError("complete result lacks authenticated fault evidence")
    mirror_fault_evidence(evidence, binding, raw, fault_report)
    row(run_id, {"running"})
    share(evidence, 0o750)
    signed_output(evidence, "result", raw, CONFIG / "controller-key", "writ-m5a12-results-v1", shared=True)


def launch_inputs(binding, image_root):
    image = trusted_input(image_root / (binding["image_sha256"] + ".qcow2"), binding["image_sha256"])
    archive = trusted_input(INPUTS / (binding["source_archive_sha256"] + ".tar"), binding["source_archive_sha256"])
    check_archive(archive, binding["source_sha"])
    if bounded(CONFIG / "control-revision").strip().decode("ascii") != binding["control_sha"]:
        raise ValueError("installed control revision differs from admission")
    image_info = parse(run(["/usr/bin/qemu-img", "info", "-f", "qcow2", "--output=json", image],
                           capture_output=True).stdout)
    if "backing-filename" in image_info or image_info.get("format-specific", {}).get("data", {}).get("data-file"):
        raise ValueError("base image has external dependencies")
    return image, archive


def require_unused_workspace(run_id, deadline):
    inventory_root()
    if any(re.fullmatch(r"[0-9a-f]{64}", entry.name) for entry in ROOT.iterdir()):
        raise ValueError("an attempt already acquired the VM workspace")
    if properties(run_id) or time.time() >= deadline:
        raise ValueError("attempt already acquired or expired")


def materialize_vm(binding, image, archive, *, fault_report=None, fault_plan=None):
    run_id = binding["run_id"]
    work = ROOT / run_id
    work.mkdir(mode=0o750)
    share(work, 0o750, STORAGE_GROUP)
    write_owner_record(work / "attempt.json", encode(binding))
    run(["/usr/bin/qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", image,
         work / "guest.qcow2"])
    share(work / "guest.qcow2", 0o640, STORAGE_GROUP, owner=pwd.getpwnam(VM_USER).pw_uid)
    seed(work, binding, archive, fault_report=fault_report, fault_plan=fault_plan)


def start_vm(run_id, deadline):
    work = ROOT / run_id
    remaining = int(deadline - time.time())
    if remaining <= 0:
        raise ValueError("attempt expired during preparation")
    run(["/usr/bin/systemd-run", "--quiet", f"--unit={unit(run_id)}",
         f"--description=Writ M5a-12 vm {run_id}", f"--property=User={VM_USER}",
         f"--property=SupplementaryGroups=kvm {STORAGE_GROUP}", "--property=Type=exec",
         "--property=RemainAfterExit=yes", "--property=KillMode=control-group",
         "--property=NoNewPrivileges=yes", "--property=PrivateNetwork=yes",
         "--property=ProtectHome=yes", "--property=ProtectSystem=strict",
         "--property=DevicePolicy=closed", "--property=DeviceAllow=/dev/kvm rw",
         f"--property=ReadWritePaths={work}/guest.qcow2",
         f"--property=RuntimeMaxSec={remaining}", "--property=TimeoutStopSec=10",
         *command(run_id)])


def execute(run_id):
    binding, deadline, _ = row(run_id, {"running"})
    verify_owner_launch(binding, deadline)
    if time.time() >= deadline:
        raise ValueError("owner-approved launch expired")
    work = ROOT / run_id
    image, archive = launch_inputs(binding, INPUTS)
    with lifecycle_lock():
        require_unused_workspace(run_id, deadline)
        current, current_deadline, _ = row(run_id, {"running"})
        if current != binding or current_deadline != deadline:
            raise ValueError("ledger launch changed during preflight")
        fault_report, fault_rows = load_package(STATE / "fault-evidence", CONFIG, binding)
        if fault_report is None and (os.path.lexists(STATE / "fault-plans" / run_id)
                                     or os.path.lexists(owner_record_path(run_id, ".fault-child"))):
            raise ValueError("admitted fault plan lacks authenticated completion")
        if fault_report is not None:
            package_plan = private_record(STATE / "fault-evidence" / run_id / "plan.json")
            verify_fault_acquisition(binding, package_plan, parse(fault_report)["child_binding"])
        claim_owner_launch(binding, deadline)
        materialize_vm(binding, image, archive, fault_report=fault_report)
        remaining = int(deadline - time.time())
        if remaining <= 0:
            raise ValueError("attempt expired during preparation")
        current, current_deadline, _ = row(run_id, {"running"})
        if current != binding or current_deadline != deadline:
            raise ValueError("ledger launch changed during resource preparation")
        start_vm(run_id, deadline)
    while time.time() < deadline:
        status = properties(run_id)
        if not status or status.get("ActiveState") == "failed":
            raise ValueError("VM execution failed")
        if status.get("ActiveState") == "active" and status.get("SubState") == "exited":
            break
        time.sleep(1)
    else:
        raise TimeoutError("VM did not stop by the deadline")
    with lifecycle_lock():
        row(run_id, {"running"})
        assert_stopped(run_id)
        if status.get("Result") != "success" or status.get("ExecMainStatus") != "0":
            raise ValueError("VM did not exit cleanly")
        raw = collect(work, run_id, deadline)
        row(run_id, {"running"})
        record_result(run_id, raw, binding,
                      broker_detail=lambda: collect(work, run_id, deadline, artifact=BROKER_RESULT),
                      observations=lambda: collect(work, run_id, deadline, artifact=OBSERVATIONS),
                      fault_report=fault_report, fault_rows=fault_rows)



def collect_stopped_fault_report(child_binding, deadline):
    """Collect while the caller holds the backend lifecycle lock."""
    check_binding(child_binding)
    run_id = child_binding["run_id"]
    if deadline != child_binding["issued"] + ATTEMPT_SECONDS:
        raise ValueError("fault child deadline differs from its admission")
    inventory_root()
    work = ROOT / run_id
    info = work.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("fault child storage is untrusted")
    marker = work / "attempt.json"
    meta = marker.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o077
            or bounded(marker) != encode(child_binding)):
        raise ValueError("fault child marker differs from its admission")
    assert_stopped(run_id)
    status = properties(run_id)
    if (not status or tuple(status.get(key) for key in ("ActiveState", "SubState", "Result", "ExecMainStatus"))
            != ("active", "exited", "success", "0") or time.time() >= deadline):
        raise ValueError("fault child did not exit cleanly within its admission")
    return collect(work, run_id, deadline, artifact=FAULT_RESULT)


def fault_admission(parent_id, *, for_launch=False):
    if os.geteuid() != 0:
        raise ValueError("fault controller requires the protected host identity")
    parent, deadline, _ = row(parent_id, {"admitted", "running"})
    verify_owner_launch(parent, deadline)
    if time.time() >= deadline or os.path.lexists(ROOT / parent_id) or properties(parent_id):
        raise ValueError("parent is expired or has acquired ordinary VM resources")
    plans = STATE / "fault-plans"
    private_directory(plans)
    directory = plans / parent_id
    private_directory(directory)
    plan = private_record(directory / "plan.json")
    signature = private_record(directory / "plan.json.sig")
    approved = verify_fault_plan(plan, signature, CONFIG / "owner.allowed", parent_binding=parent)
    child = approved["child_binding"]
    if not for_launch:
        verify_fault_acquisition(parent, plan, child)
    return parent, plan, signature, child


def fault_ledger(mode):
    directory = STATE / "fault-ledger"
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("fault ledger directory is not protected")
    path = directory / LEDGER_NAME
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_nlink != 1:
        raise ValueError("fault observer ledger is not protected")
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=5, isolation_level=None)


@contextmanager
def fault_parent_fence():
    database = STATE / "controller.sqlite"
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=5)) as normal:
        normal.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            normal.rollback()


def check_fault_parent_pending(parent):
    database = STATE / "controller.sqlite"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        approved = db.execute(
            """SELECT binding,deadline FROM attempts WHERE id=? AND state='admitted' AND deadline>?
               AND EXISTS (SELECT 1 FROM pending_status WHERE attempt_id=attempts.id)
               AND NOT EXISTS (SELECT 1 FROM publication_intent)""",
            (parent["run_id"], int(time.time())),
        ).fetchone()
    if not approved or approved[0] != encode(parent):
        raise ValueError("fault parent lacks exact current admission and acknowledged pending status")
    if approved[1] != parent["issued"] + ATTEMPT_SECONDS:
        raise ValueError("fault parent deadline differs from its admission")
    return approved[1]


def fault_acquisition(parent, plan, child):
    return {"parent": parent, "child": child, "plan_sha256": hashlib.sha256(plan).hexdigest()}


def read_fault_acquisition(parent):
    raw = private_record(owner_record_path(parent["run_id"], ".fault-child"))
    acquired = parse(raw)
    if (not isinstance(acquired, dict) or set(acquired) != {"parent", "child", "plan_sha256"}
            or encode(acquired) != raw or encode(acquired["parent"]) != encode(parent)
            or not isinstance(acquired["plan_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", acquired["plan_sha256"])):
        raise ValueError("fault acquisition differs from its parent approval")
    check_binding(acquired["child"])
    if acquired["child"]["run_id"] == parent["run_id"]:
        raise ValueError("fault acquisition does not identify a separate child")
    return acquired


def verify_fault_acquisition(parent, plan, child):
    if read_fault_acquisition(parent) != fault_acquisition(parent, plan, child):
        raise ValueError("fault plan changed after durable child acquisition")


def publish_fault_acquisition(parent, plan, child):
    path = owner_record_path(parent["run_id"], ".fault-child")
    if os.path.lexists(path):
        raise ValueError("parent fault acquisition was already consumed")
    # The lifecycle lock serializes the only writer; only root can modify this directory.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".fault-acquisition-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(encode(fault_acquisition(parent, plan, child)))
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
            fsync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def require_unused_child_id(db, child_id):
    if any(os.path.lexists(owner_record_path(child_id, suffix)) for suffix in (".approved", ".launched")):
        raise ValueError("fault child identifier was already consumed")
    ordinary = STATE / "controller.sqlite"
    with closing(sqlite3.connect(ordinary.as_uri() + "?mode=ro", uri=True, timeout=5)) as normal:
        if normal.execute("SELECT 1 FROM attempts WHERE id=?", (child_id,)).fetchone():
            raise ValueError("fault child identifier belongs to an ordinary attempt")
    if db.execute("SELECT 1 FROM attempts WHERE id=?", (child_id,)).fetchone():
        raise ValueError("fault child identifier already has a ledger record")


def launch_fault_child(parent_id):
    parent, plan, _, child = fault_admission(parent_id, for_launch=True)
    fault_images = INPUTS / "fault"
    info = fault_images.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("fault image inventory is untrusted")
    image, archive = launch_inputs(child, fault_images)
    run_id = child["run_id"]
    deadline = child["issued"] + ATTEMPT_SECONDS
    with lifecycle_lock(), closing(fault_ledger("rw")) as db:
        current_parent, current_plan, _, current_child = fault_admission(parent_id, for_launch=True)
        if (current_parent, current_plan, current_child) != (parent, plan, child):
            raise ValueError("fault admission changed during preflight")
        check_fault_parent_pending(parent)
        if not child["issued"] <= time.time() < child["expires"]:
            raise ValueError("fault child approval is stale")
        require_unused_workspace(run_id, deadline)
        if os.path.lexists(STATE / "fault-evidence" / parent_id):
            raise ValueError("parent fault evidence already finalized")
        require_unused_child_id(db, run_id)
        publish_fault_acquisition(parent, plan, child)
        write_owner_record(owner_record_path(run_id, ".approved"), encode(child))
        claim_owner_launch(child, deadline)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS fault_children (
                parent_id TEXT PRIMARY KEY, child_id TEXT UNIQUE NOT NULL)""")
            db.execute("INSERT INTO fault_children(parent_id,child_id) VALUES(?,?)", (parent_id, run_id))
            db.execute(
                "INSERT INTO attempts(id,binding,deadline,state) VALUES(?,?,?,'fault-running')",
                (run_id, encode(child), deadline),
            )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        materialize_vm(child, image, archive, fault_plan=plan)
        with fault_parent_fence():
            parent_deadline = check_fault_parent_pending(parent)
            start_vm(run_id, min(deadline, parent_deadline))


def record_fault_child(parent_id):
    with lifecycle_lock(), closing(fault_ledger("rw")) as db:
        parent, plan, signature, child = fault_admission(parent_id)
        deadline = child["issued"] + ATTEMPT_SECONDS
        _, recorded_deadline, _ = child_row(db, child, {"fault-running"})
        if recorded_deadline != deadline:
            raise ValueError("fault child ledger deadline differs from its admission")
        verify_protected_launch_claim(child, deadline)
        raw = collect_stopped_fault_report(child, deadline)
        record_stopped_fault_report(
            db, plan, signature, CONFIG / "owner.allowed", parent_binding=parent, collected_raw=raw,
            evidence_root=STATE / "fault-evidence", controller_key=CONFIG / "controller-key",
            controller_signers=CONFIG / "controller.allowed",
        )


def finalize_fault_child(parent_id):
    with lifecycle_lock(), closing(fault_ledger("rw")) as db:
        parent, _, _, child = fault_admission(parent_id)
        run_id = child["run_id"]
        receipt = RECEIPTS / (run_id + ".json")
        signature = RECEIPTS / (run_id + ".sig")
        if not os.path.lexists(receipt) or not os.path.lexists(signature):
            fault_observation(db, run_id)
            run([SYSTEMCTL, "start", f"writ-m5a12-observe-fault@{run_id}.service"], timeout=25)
        with fault_parent_fence():
            current_parent, _, _, current_child = fault_admission(parent_id)
            if (current_parent, current_child) != (parent, child):
                raise ValueError("fault parent changed during independent observation")
            finalize_fault_report(
                db, read_bounded(receipt), signature, evidence_root=STATE / "fault-evidence",
                parent_binding=parent, child_binding=child, owner_signers=CONFIG / "owner.allowed",
                controller_signers=CONFIG / "controller.allowed", observer_signers=CONFIG / "observer.allowed",
            )


def verify_protected_launch_claim(binding, deadline):
    verify_owner_launch(binding, deadline)
    path = owner_record_path(binding["run_id"], ".launched")
    claim = path.lstat()
    if (not stat.S_ISREG(claim.st_mode) or claim.st_uid != 0 or claim.st_mode & 0o077
            or bounded(path) != LAUNCH_CLAIM):
        raise ValueError("attempt storage lacks a protected launch claim")


def destroy(run_id):
    with lifecycle_lock():
        binding, deadline, _ = row(run_id, {"evidenced", "recovering"})
        if os.path.lexists(owner_record_path(run_id, ".fault-child")):
            recover_fault_resources(binding)
        destroy_resources(binding, deadline)


def recover_fault_resources(parent):
    # The ordinary watchdog reaches this path with the lifecycle lock held.
    child = read_fault_acquisition(parent)["child"]
    child_id = child["run_id"]
    with closing(fault_ledger("rw")) as db:
        entry = db.execute("SELECT binding,state,deadline FROM attempts WHERE id=?", (child_id,)).fetchone()
        if entry is not None and entry[0] != encode(child):
            raise ValueError("fault recovery ledger differs from its owner plan")
        if entry is None or entry[1] in {"fault-complete", "fault-recovered"}:
            if os.path.lexists(ROOT / child_id) or any(properties(child_id, role) for role in RESOURCES):
                raise ValueError("unexpected resources for a child with no recoverable fault claim")
            for role in RESOURCES:
                assert_stopped(child_id, role)
            return
        if entry[0] != encode(child) or entry[1] not in {"fault-running", "fault-evidenced"}:
            raise ValueError("fault recovery ledger differs from its owner plan")
        verify_protected_launch_claim(child, entry[2])
        destroy_resources(child, entry[2])
        db.execute("UPDATE attempts SET state='fault-recovered' WHERE id=? AND binding=? AND state=?",
                   (child_id, entry[0], entry[1]))


def destroy_fault_child(parent_id):
    with lifecycle_lock(), closing(fault_ledger("ro")) as db:
        parent, parent_deadline, _ = row(parent_id, {"admitted", "running", "recovering", "failed"})
        verify_owner_launch(parent, parent_deadline)
        child = read_fault_acquisition(parent)["child"]
        _, deadline, _ = child_row(db, child, {"fault-running", "fault-evidenced"})
        if deadline != child["issued"] + ATTEMPT_SECONDS:
            raise ValueError("fault child ledger deadline differs from its admission")
        verify_protected_launch_claim(child, deadline)
        destroy_resources(child, deadline)


def destroy_resources(binding, deadline):
    run_id = binding["run_id"]
    inventory_root()
    for resource in RESOURCES:
        if properties(run_id, resource):
            run([SYSTEMCTL, "stop", unit(run_id, resource)])
        assert_stopped(run_id, resource)
    work = ROOT / run_id
    if work.is_symlink():
        raise ValueError("attempt path is a symlink")
    if work.exists():
        if work.stat().st_uid != 0 or not shutil.rmtree.avoids_symlink_attacks:
            raise ValueError("attempt path cannot be removed safely")
        marker = work / "attempt.json"
        if not os.path.lexists(marker):
            verify_protected_launch_claim(binding, deadline)
            work.rmdir()
            return
        marker_info = marker.lstat()
        if not stat.S_ISREG(marker_info.st_mode) or marker_info.st_uid != 0:
            raise ValueError("attempt storage ownership marker differs from admission")
        recorded = bounded(marker)
        expected = encode(binding)
        if recorded != expected:
            # A crash can interrupt the first write, before any overlay or
            # seed is created. Require the exact prefix and empty staging.
            if not expected.startswith(recorded) or set(work.iterdir()) != {marker}:
                raise ValueError("attempt storage ownership marker differs from admission")
            verify_protected_launch_claim(binding, deadline)
        # Refuse to traverse over a mount, even if it was placed under this attempt.
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            mount = line.split()[4]
            if mount == str(work) or mount.startswith(str(work) + "/"):
                raise ValueError("attempt directory contains a mount")
        shutil.rmtree(work)

def observe_resources_absent(run_id):
    inventory_root()
    for resource in RESOURCES:
        status = properties(run_id, resource)
        if status and status["ActiveState"] not in {"inactive", "failed"}:
            raise ValueError(f"attempt {resource} is still registered and active")
        assert_stopped(run_id, resource)
    if os.path.lexists(ROOT / run_id):
        raise ValueError("attempt storage still exists")



def sign_observed_absence(binding, evidence):
    run_id = binding["run_id"]
    observe_resources_absent(run_id)
    # This VM profile creates no ephemeral credentials or external registrations.
    key = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "observer-key"
    signed_output(RECEIPTS, run_id, absence_record(binding, evidence), key, "writ-m5a12-absence-v1")


def observe(run_id):
    binding, _, evidence = row(run_id, {"evidenced", "recovering"})
    path = STATE / "fault-ledger"
    if os.path.lexists(path):
        with closing(fault_ledger("ro")) as db:
            schema = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fault_children'").fetchone()
            if schema:
                child = db.execute("SELECT child_id FROM fault_children WHERE parent_id=?", (run_id,)).fetchone()
                if child:
                    unit(child[0])
                    if child[0] == run_id:
                        raise ValueError("fault ledger links the parent to itself")
                    observe_resources_absent(child[0])
    sign_observed_absence(binding, evidence)


def observe_fault(run_id):
    unit(run_id)
    with closing(fault_ledger("ro")) as db:
        binding, evidence = fault_observation(db, run_id)
    sign_observed_absence(binding, evidence)


def inventory_root():
    metadata = ROOT.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o022:
        raise ValueError("attempt storage inventory root is untrusted")


def request_observation(run_id):
    unit(run_id)
    row(run_id, {"evidenced", "recovering"})
    run([SYSTEMCTL, "start", f"writ-m5a12-observe@{run_id}.service"], timeout=25)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("execute", "destroy", "observe", "observe-fault", "request-observation",
                                              "launch-fault", "record-fault", "destroy-fault", "finalize-fault"))
    parser.add_argument("run_id")
    args = parser.parse_args()
    {"execute": execute, "destroy": destroy, "observe": observe,
     "observe-fault": observe_fault, "request-observation": request_observation,
     "launch-fault": launch_fault_child, "record-fault": record_fault_child, "destroy-fault": destroy_fault_child,
     "finalize-fault": finalize_fault_child}[args.operation](args.run_id)
