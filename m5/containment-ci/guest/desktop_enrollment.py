"""Tie the synthetic desktop enrollment prerequisite to the current boot and attempt."""

import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from fault_seed import mount_id, verify_seed_mount
from gate_evidence import check_binding, encode, parse

PROGRAM = Path("/opt/writ-ci/desktop-bootstrap/desktop-qualification-bootstrap")
MEDIA = Path("/run/writ-ci-seed")
RECEIPT = Path("/run/writ-desktop-enrollment.json")
SOURCE_REVISION = Path("/opt/writ-ci/guest/source-revision")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
CONFIG = Path("/etc/writ/service.json")
LEDGER = Path("/var/lib/writ/ledger/ledger.db")
LIMIT = 65536
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def verify_enrollment_helper(expected):
    for parent in PROGRAM.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("bootstrap program parent is unprotected")
    fd = os.open(PROGRAM, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o755 or hashlib.file_digest(source, "sha256").hexdigest() != expected):
            raise ValueError("bootstrap program differs from the reviewed artifact")


def seed_binding():
    directory = os.open(MEDIA, READ_FLAGS | os.O_DIRECTORY)
    try:
        mount = verify_seed_mount(MEDIA, directory)
        descriptor = os.open("binding.json", READ_FLAGS, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                    or mount_id(source.fileno()) != mount):
                raise ValueError("unprotected desktop seed binding")
            raw = source.read(LIMIT + 1)
    finally:
        os.close(directory)
    binding = parse(raw)
    check_binding(binding)
    if raw != encode(binding) or SOURCE_REVISION.read_text().strip() != binding["source_sha"]:
        raise ValueError("desktop seed differs from installed qualification source")
    return binding


def enrollment_context(binding, browser, device, service_uid):
    check_binding(binding)
    if device is None:
        raise ValueError("a designated synthetic FIDO device is required for enrollment")
    boot = BOOT_ID.read_text().strip()
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot):
        raise ValueError("guest boot identity is unavailable")
    ledger = LEDGER.lstat()
    if (not stat.S_ISREG(ledger.st_mode) or ledger.st_uid != service_uid or ledger.st_mode & 0o077
            or ledger.st_nlink != 1):
        raise ValueError("synthetic desktop ledger identity is unprotected")
    fd = os.open(CONFIG, READ_FLAGS)
    with os.fdopen(fd, "rb") as source:
        config = os.fstat(source.fileno())
        if not stat.S_ISREG(config.st_mode) or config.st_uid != 0 or config.st_mode & 0o022:
            raise ValueError("synthetic desktop configuration is unprotected")
        data = source.read(LIMIT + 1)
        if not 0 < len(data) <= LIMIT:
            raise ValueError("synthetic desktop configuration has invalid size")
    return {
        "binding": binding, "boot_id": boot, "browser": browser,
        "device_designation_sha256": hashlib.sha256(encode(device)).hexdigest(),
        "service_config_sha256": hashlib.sha256(data).hexdigest(),
        "ledger_device": ledger.st_dev, "ledger_inode": ledger.st_ino,
    }


def receipt_record(context, helper_sha256):
    if not isinstance(helper_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", helper_sha256):
        raise ValueError("invalid desktop bootstrap helper digest")
    return {"contract": "writ-desktop-enrollment/1", "context": context, "helper_sha256": helper_sha256}


def validate_receipt(raw, context):
    record = parse(raw)
    helper = record.get("helper_sha256") if isinstance(record, dict) else None
    if raw != encode(receipt_record(context, helper)):
        raise ValueError("desktop enrollment is stale or differs from the current guest")
    return helper


def require_enrollment(context):
    descriptor = os.open(RECEIPT, READ_FLAGS)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("desktop enrollment receipt is not root-private")
        return validate_receipt(source.read(LIMIT + 1), context)


def publish_enrollment(context, helper_sha256):
    raw = encode(receipt_record(context, helper_sha256))
    with tempfile.NamedTemporaryFile(dir=RECEIPT.parent, prefix=".writ-desktop-enrollment-") as temporary:
        temporary.write(raw)
        temporary.flush()
        os.fsync(temporary.fileno())
        os.link(temporary.name, RECEIPT, follow_symlinks=False)
    directory = os.open(RECEIPT.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
