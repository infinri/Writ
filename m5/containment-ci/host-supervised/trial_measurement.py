"""Verify independent measurements against the public key pinned in an admitted plan."""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

from gate_evidence import check_binding, encode, parse


KEY_ARTIFACT = "qualification/measurement.pub"
NAMESPACE = "writ-m5a12-trial-measurement-v1"
INBOX = Path("/run/writ-ci-measurements")


def read_trial(case, *, request=None):
    """Read a completed trial. A reviewed collector can also wait for the ordinary window to close."""
    if not re.fullmatch(r"P-[A-Z-]+", case):
        raise ValueError("invalid trial name")
    directory = INBOX.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0 or directory.st_mode & 0o022:
        raise ValueError("unsafe trial measurement directory")
    if request is not None:
        # The external collector owns its evidence, observations and signing key.
        # Only publish the correlation inputs it needs to identify a completed window.
        with tempfile.NamedTemporaryFile(dir=INBOX) as tmp:
            tmp.write(encode(request))
            tmp.flush()
            os.link(tmp.name, INBOX / (case + ".request.json"))
    deadline = time.monotonic() + 5
    while True:
        try:
            fd = os.open(INBOX / (case + ".json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            break
        except FileNotFoundError:
            if request is None or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != 0
                or info.st_mode & 0o022 or not 0 < info.st_size <= 65536):
            raise ValueError("unsafe measurement input")
        raw = stream.read(65537)
        after = os.fstat(stream.fileno())
        if (len(raw) != info.st_size or (after.st_ctime_ns, after.st_size) != (info.st_ctime_ns, info.st_size)):
            raise ValueError("measurement changed while reading")
    record = parse(raw)
    if type(record) is not dict or encode(record) != raw:
        raise ValueError("noncanonical measurement input")
    return record


def verified_measurement(envelope, case, parent, child, artifacts):
    """Authenticate data only. The caller checks what the measurements establish."""
    check_binding(parent)
    check_binding(child)
    if type(artifacts) is not dict:
        raise ValueError("missing admitted artifact inventory")
    if type(envelope) is not dict or envelope.keys() != {"statement", "signature", "public_key"}:
        raise ValueError("row lacks independently verified trial measurement")
    statement = envelope["statement"]
    key = envelope["public_key"]
    signature = envelope["signature"]
    if (type(key) is not str or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}\n", key)
            or artifacts.get(KEY_ARTIFACT) != hashlib.sha256(key.encode("ascii")).hexdigest()):
        raise ValueError("measurement key differs from the admitted plan")
    if (type(statement) is not dict or statement.keys() != {
            "contract", "case", "parent_binding", "child_binding", "observation"}
            or statement["contract"] != "writ-m5a12-trial-measurement/1" or statement["case"] != case
            or encode(statement["parent_binding"]) != encode(parent) or encode(statement["child_binding"]) != encode(child)
            or type(statement["observation"]) is not dict
            or type(signature) is not str or not signature.isascii() or not 1 <= len(signature) <= 2048):
        raise ValueError("independent measurement has unexpected bindings or signature")
    with tempfile.TemporaryDirectory() as directory:
        allowed = Path(directory) / "allowed"
        detached = Path(directory) / "signature"
        allowed.write_bytes(b"measurement " + key.encode("ascii"))
        detached.write_bytes(signature.encode("ascii"))
        subprocess.run(["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", "measurement",
                        "-n", NAMESPACE, "-s", str(detached)], input=encode(statement),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
    return statement["observation"]
