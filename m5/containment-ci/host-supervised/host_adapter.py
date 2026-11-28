"""Fixed host-only calls into the owner-installed VM and observer services."""
import os
from pathlib import Path
import re
import subprocess

BACKEND = Path("/usr/local/libexec/writ-m5a12")
TIMEOUTS = {"execute-attempt": 3000, "destroy-attempt": 60, "request-absence-observation": 30}


def check_backend():
    for operation in TIMEOUTS:
        path = BACKEND / operation
        if not path.is_file() or not os.access(path, os.X_OK):
            raise FileNotFoundError(f"required host adapter is unavailable: {path}")


def invoke(operation, run_id, *, timeout=None):
    if operation not in TIMEOUTS or not re.fullmatch("[0-9a-f]{64}", run_id):
        raise ValueError("invalid controller operation or attempt ID")
    limit = TIMEOUTS[operation]
    subprocess.run([BACKEND / operation, run_id], stdin=subprocess.DEVNULL,
                   timeout=limit if timeout is None else min(timeout, limit), check=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=TIMEOUTS)
    parser.add_argument("run_id")
    args = parser.parse_args()
    invoke(args.operation, args.run_id)
