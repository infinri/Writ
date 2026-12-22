"""Exercise a native Linux service installation in a disposable directory."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
from tempfile import TemporaryDirectory


ELF_MACHINE = {"aarch64": 183, "x86_64": 62}


def sha256(path):
    with path.open("rb") as artifact:
        return file_digest(artifact, "sha256").hexdigest()


def rehearse(binary, architecture, *, source_commit=None, runtime_bom_path=None):
    if platform.system() != "Linux" or platform.machine() != architecture:
        raise ValueError("the requested native Linux architecture is unavailable")
    uid, gid = os.getuid(), os.getgid()
    if uid == 0 or gid == 0:
        raise ValueError("run the rehearsal as a non-root user")

    with TemporaryDirectory(prefix="writ-install-") as scratch:
        root = Path(scratch)
        installed = root / "writ-serviced"
        shutil.copyfile(binary, installed)
        installed.chmod(0o700)
        with installed.open("rb") as artifact:
            header = artifact.read(20)
        if header[:7] != b"\x7fELF\x02\x01\x01" or int.from_bytes(header[18:20], "little") != ELF_MACHINE[architecture]:
            raise ValueError("the installed executable does not match the native ELF architecture")
        digest = sha256(installed)
        if digest != sha256(binary):
            raise ValueError("the installed executable differs from the build")
        config = root / "service.json"
        config.write_text(json.dumps({
            "contract": "writ-service-config/1",
            "service": {"uid": uid, "gid": gid},
            "identities": {"agent_uids": [4000001], "desktop_uids": [4000100], "job_uid": 4000200},
            "ledger": str(root / "ledger.db"),
            "snapshots": str(root / "snapshots.db"),
            "keys": {"dir": str(root / "keys")},
            "sockets": {"host": str(root / "host.sock"), "admin": str(root / "admin.sock")},
            "host_bindings": [{
                "uid": 4000001, "tenant_id": "rehearsal", "project_id": "install",
                "principal_id": "agent:rehearsal", "roles": ["agent"], "adapter_id": "rehearsal",
                "ingress_key_id": "ingress/rehearsal",
            }],
            "approval": {"port": 8765, "channel": "install-rehearsal", "subject_issuer": "writ-local"},
        }))
        invocation = ["sudo", "-n", "setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", str(installed)]
        subprocess.run([*invocation, "--init", "--config", str(config)], check=True, timeout=30)
        request = json.dumps({"contract": "writ-bootstrap-status/1", "subject": "install-rehearsal"})
        request_path = root / "status-request.json"
        request_path.write_text(request + "\n")
        status = subprocess.run(
            [*invocation, "--bootstrap-status", "--config", str(config)],
            input=request + "\n", text=True, capture_output=True, check=True, timeout=30,
        )
        verifier = Path(__file__).resolve().parents[2] / "m5/authenticator-trials/verify_readback.py"
        report = subprocess.run(
            ["python3", "-B", str(verifier), str(request_path)], input=status.stdout,
            text=True, capture_output=True, check=True, timeout=10,
        )
        if json.loads(report.stdout)["sequence"] is not None:
            raise ValueError("a fresh installation unexpectedly contains a committed bootstrap")
        if source_commit is not None:
            from service_runtime_bom import runtime_inventory

            bom = runtime_inventory(installed, architecture, source_commit, digest)
            encoded = json.dumps(bom, sort_keys=True, separators=(",", ":"))
            if runtime_bom_path is not None:
                with runtime_bom_path.open("x", encoding="ascii") as stream:
                    stream.write(encoded + "\n")
            print(encoded)
        print(json.dumps({"architecture": architecture, "service_sha256": digest,
                          "installed_bytes": installed.stat().st_size, "bootstrap_status": "verified"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--architecture", required=True, choices=ELF_MACHINE)
    parser.add_argument("--source-commit", help="Record the installed ELF file inventory against this Git commit")
    parser.add_argument("--runtime-bom", type=Path, help="Also retain the installed ELF inventory at a new path")
    args = parser.parse_args()
    if args.runtime_bom and not args.source_commit:
        parser.error("--runtime-bom requires --source-commit")
    rehearse(args.binary, args.architecture, source_commit=args.source_commit, runtime_bom_path=args.runtime_bom)
