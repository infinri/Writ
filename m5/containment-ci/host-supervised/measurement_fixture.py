"""Test-only disposable signing identities for conventional evidence regressions."""
import subprocess

from gate_evidence import encode
from trial_measurement import NAMESPACE as MEASUREMENT_NAMESPACE


def measured_fixture(directory, parent, child, case, observation):
    key = directory / "test-measurement"
    if not key.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    public = " ".join(key.with_suffix(".pub").read_text().split()[:2]) + "\n"
    statement = {"contract": "writ-m5a12-trial-measurement/1", "case": case, "parent_binding": parent,
                 "child_binding": child, "observation": observation}
    signature = subprocess.check_output(["ssh-keygen", "-Y", "sign", "-f", key, "-n", MEASUREMENT_NAMESPACE],
                                        input=encode(statement), stderr=subprocess.DEVNULL).decode("ascii")
    return {"statement": statement, "public_key": public, "signature": signature}
