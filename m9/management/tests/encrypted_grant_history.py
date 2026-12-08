"""Use the grant-history integration test's current auditor and recovered stores."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


phase, script, manage, root, through, commitment = sys.argv[1:]
root = Path(root)
work = root / "review"
os.umask(0o077)


def invoke(mode, generation, *, accepted=True, **overrides):
    profile = work / f"profile-{generation}"
    cert = work / f"cert-{generation}"
    envelope = work / f"history-{generation}.cms"
    fields = dict(tenant="tenant", project="one", profile=profile, scratch=work,
                  recipient=cert, profile_sha256=sha(profile))
    if mode != "verify":
        fields.update(manage=manage, management_db=root / "management.sqlite", credential=root / "credential")
    if mode == "export":
        fields["through"] = through
    else:
        fields.update(cipher_sha256=sha(envelope), sha256=commitment, key=work / f"key-{generation}")
    if mode == "verify-restored":
        fields.update(management_db=root / "restored-management.sqlite", identity_db=root / "restored-identity.sqlite")
    fields.update(overrides)
    path = fields.pop("output", envelope)
    args = [sys.executable, "-E", "-s", "-S", "-B", script, mode + "-encrypted", path]
    for name, value in fields.items():
        args.extend(("--" + name.replace("_", "-"), str(value)))
    called = subprocess.run(args, capture_output=True, timeout=20)
    if accepted:
        assert called.returncode == 0, called.stderr
        return json.loads(called.stdout)
    assert called.returncode and not called.stdout, (called.stdout, called.stderr)


if phase == "authorized":
    for generation in (1, 2):
        cert = work / f"cert-{generation}"
        key = work / f"key-{generation}"
        subprocess.run(["/usr/bin/openssl", "req", "-provider", "default", "-x509", "-newkey", "rsa:2048",
                        "-nodes", "-subj", "/CN=disposable-auditor", "-days", "1", "-keyout", key,
                        "-out", cert], check=True, capture_output=True,
                       env={"PATH": "/usr/bin:/bin", "OPENSSL_CONF": "/dev/null"})
        (work / f"profile-{generation}").write_text(json.dumps({
            "contract": "writ-encrypted-grant-history/1", "tenant": "tenant", "project": "one",
            "generation": generation, "max_bytes": 1048576, "recipient_sha256": sha(cert)}))
        exported = invoke("export", generation)
        assert exported["sha256"] == commitment and exported["through"] == int(through)
        assert exported["cipher_sha256"] == sha(work / f"history-{generation}.cms")
        assert invoke("verify", generation)["events"] == 102
        assert invoke("verify-restored", generation)["sha256"] == commitment
    assert sha(work / "history-1.cms") != sha(work / "history-2.cms")
    invoke("verify", 2, accepted=False, key=work / "key-1")
    invoke("verify", 2, accepted=False, recipient=work / "cert-1")
    invoke("verify", 2, accepted=False, project="other")
    invoke("verify", 2, accepted=False, sha256="0" * 64)
    bad = work / "altered.cms"
    content = bytearray((work / "history-2.cms").read_bytes())
    content[-1] ^= 1
    bad.write_bytes(content)
    invoke("verify", 2, accepted=False, output=bad)
    invoke("verify", 2, accepted=False, output=bad, cipher_sha256=sha(bad))
elif phase == "revoked":
    new = work / "denied.cms"
    invoke("export", 2, accepted=False, output=new)
    assert not new.exists()
    invoke("verify-restored", 2, accepted=False)
else:
    raise ValueError("unknown test phase")
