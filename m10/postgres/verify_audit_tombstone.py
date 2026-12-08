"""Attest a signed expiry statement using the configured PostgreSQL verifier login."""

import argparse
import hashlib
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory


def sql(statement, **values):
    command = ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"]
    for name, value in values.items():
        command.extend(["-v", name + "=" + str(value)])
    return subprocess.check_output(command, input=statement, text=True).strip()


def verify(tenant, project, after, public_key, key_sha256, signature):
    # RFC 8410 SubjectPublicKeyInfo for id-Ed25519, with absent parameters.
    der = public_key.read_bytes()
    if (len(der) != 44 or der[:12].hex() != "302a300506032b6570032100"
            or hashlib.sha256(der).hexdigest() != key_sha256):
        raise ValueError("independently configured signing key differs")
    sig = signature.read_bytes()
    if len(sig) != 64:
        raise ValueError("invalid Ed25519 signature")
    args = {"t": tenant, "p": project, "lo": after}
    encoded = sql("""SELECT encode(writ_ledger.audit_expiry_statement(
                    :'t',:'p',:'lo'::bigint),'hex');""", **args)
    if not re.fullmatch(r"[a-f0-9]{2,65536}", encoded):
        raise ValueError("expiry statement unavailable")
    with TemporaryDirectory() as directory:
        key, message, signed = (Path(directory) / name for name in ("public.der", "message", "signature"))
        key.write_bytes(der)
        message.write_bytes(bytes.fromhex(encoded))
        signed.write_bytes(sig)
        subprocess.run(["/usr/bin/openssl", "pkeyutl", "-provider", "default", "-verify", "-pubin",
                        "-inkey", key, "-keyform", "DER", "-rawin", "-in", message, "-sigfile", signed],
                       check=True, env={"PATH": "/usr/bin:/bin", "OPENSSL_CONF": "/dev/null"},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sql("""SELECT writ_ledger.record_audit_expiry_verification(:'t',:'p',:'lo'::bigint,
        decode(:'message','hex'),decode(:'key','hex'),decode(:'sig','hex'));""",
        **args, message=encoded, key=key_sha256, sig=sig.hex())
    return hashlib.sha256(bytes.fromhex(encoded)).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("tenant", "project", "key-sha256"):
        parser.add_argument("--" + field, required=True)
    parser.add_argument("--after", required=True, type=int)
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--signature", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(verify(args.tenant, args.project, args.after, args.public_key, args.key_sha256, args.signature))
    except (OSError, ValueError, subprocess.CalledProcessError):
        parser.exit(1, "audit expiry verification unavailable\n")


if __name__ == "__main__":
    main()
