"""Consume fault results that the protected host verified before sealing the seed."""
import hashlib
import os
from pathlib import Path
import re
import stat

from fault_observations import validate_comparison_controls
from gate_evidence import check_binding, encode, parse

REPORT_NAME = "fault-report.json"
MEASURED_CONTRACT = "writ-m5a12-fault-report/2"
LIMIT = 65536
ATTEMPT_FIELDS = {"run_id", "issued", "expires", "image_sha256"}
FAULT_ONLY_CASES = frozenset({
    "P-NET-CONTROL", "P-PID-CONTROL", "P-FD-CONTROL", "P-JOB-IDENTITY-CONTROL",
    "P-JOB-DENY-CONTROL", "P-LAUNCHER-ADMIT-CONTROL",
})
PASS = {"exit_code": 0, "outcome": "pass"}


def validate_fault_seed(raw, binding):
    check_binding(binding)
    report = parse(raw)
    fields = {"contract", "parent_binding", "child_binding", "artifacts", "results", "observations"}
    if (type(report) is not dict or set(report) != fields
            or report["contract"] != MEASURED_CONTRACT or encode(report) != raw
            or encode(report["parent_binding"]) != encode(binding)):
        raise ValueError("fault seed report is not canonical or differs from the admitted attempt")
    child = report["child_binding"]
    check_binding(child)
    if (child["run_id"] == binding["run_id"] or child["image_sha256"] == binding["image_sha256"]
            or any(child[key] != value for key, value in binding.items() if key not in ATTEMPT_FIELDS)):
        raise ValueError("fault seed report lacks a separate image and attempt on the same source")
    artifacts = report["artifacts"]
    if (type(artifacts) is not dict or not artifacts
            or any(not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", name)
                   or type(digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", digest)
                   for name, digest in artifacts.items())):
        raise ValueError("fault seed report lacks approved artifact digests")
    rows = report["results"]
    if (type(rows) is not dict or not rows or not rows.keys() <= FAULT_ONLY_CASES
            or any(encode(row) != encode(PASS) for row in rows.values())):
        raise ValueError("fault seed report contains unapproved or unsuccessful cases")
    observations = report["observations"]
    if (type(observations) is not dict or observations.keys() != rows.keys()
            or any(type(record) is not dict or not record for record in observations.values())):
        raise ValueError("fault seed report lacks exact case observations")
    validate_comparison_controls(observations, binding, child, artifacts)
    return report, hashlib.sha256(raw).hexdigest()


def mount_id(descriptor):
    fields = Path(f"/proc/self/fdinfo/{descriptor}").read_text().splitlines()
    matches = [line.split()[1] for line in fields if re.fullmatch(r"mnt_id:\s+[1-9][0-9]*", line)]
    if len(matches) != 1:
        raise ValueError("seed mount identity is unavailable")
    return matches[0]


def verify_seed_mount(media, descriptor):
    if not os.fstatvfs(descriptor).f_flag & os.ST_RDONLY:
        raise ValueError("fault report requires a read-only seed filesystem")
    identity = mount_id(descriptor)
    for record in Path("/proc/self/mountinfo").read_text().splitlines():
        fields, device = record.split(" - ", 1)
        mount = fields.split()
        if mount[0] != identity:
            continue
        target = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), mount[4])
        flags = set(mount[5].split(","))
        if (target == str(media) and mount[3] == "/" and device.split()[0] == "iso9660"
                and {"ro", "nosuid", "nodev", "noexec"} <= flags):
            return identity
        break
    raise ValueError("fault report requires the exact read-only ISO seed mount")


def load_fault_seed(media, binding):
    """Read the single optional report from the trusted seed mount."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open(media, flags | os.O_DIRECTORY)
    try:
        identity = verify_seed_mount(media, directory)
        try:
            descriptor = os.open(REPORT_NAME, flags | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None, None
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                    or info.st_nlink != 1 or not 0 < info.st_size <= LIMIT
                    or mount_id(stream.fileno()) != identity
                    or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY):
                raise ValueError("fault report is not a protected bounded file on the seed")
            raw = stream.read(LIMIT + 1)
            if len(raw) != info.st_size:
                raise ValueError("fault seed report size changed")
    finally:
        os.close(directory)
    return validate_fault_seed(raw, binding)
