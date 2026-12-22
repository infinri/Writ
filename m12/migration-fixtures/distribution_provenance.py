"""Prepare and verify signed provenance for Writ's reproducible distribution assembly."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from assemble_distribution import write_payload
from installed_release import _ArchiveHash
from native_distribution_stage import _stage_native
from release_evidence import Candidate, sha256
from runtime_bom import BOM_LIMIT, _pin, _read_regular
from install_inputs import binary_digest

SOURCE = "git+https://github.com/infinri/Writ.git"
BUILD_TYPE = "https://github.com/infinri/Writ#distribution-assembly/v1"


def statement(root, files, archive, *, source_commit, profile, builder, expected_sha256):
    """Reproduce the payload from reviewed inputs and compare the delivered file."""
    payload = _statement(files, archive, source_commit, profile, builder, expected_sha256)
    reconstructed = _ArchiveHash()
    write_payload(root, files, reconstructed)
    if reconstructed.digest.hexdigest() != expected_sha256 or binary_digest(archive) != expected_sha256:
        raise ValueError("delivered archive differs from the reviewed assembly")
    return payload


def _statement(files, archive, source_commit, profile, builder, expected_sha256):
    candidate = Candidate(source_commit, expected_sha256, profile)
    if not builder.strip() or not builder.isprintable() or len(builder) > 512:
        raise ValueError("expected a release builder identifier")
    provenance = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": archive.name, "digest": {"sha256": candidate.build_sha256}}],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": BUILD_TYPE,
                "externalParameters": {"profile": profile},
                "resolvedDependencies": [
                    {"uri": SOURCE, "digest": {"gitCommit": source_commit}},
                    {"name": "delivery-file-list", "digest": {"sha256": sha256(files)}},
                ],
            },
            "runDetails": {"builder": {"id": builder}},
        },
    }
    return (json.dumps(provenance, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def verify_signature(payload, signature, keyring, *, expected_keyring_sha256, signer):
    """Verify one detached binary-document signature using the admitted public keyring."""
    if sha256(keyring) != _pin(expected_keyring_sha256):
        raise ValueError("release keyring differs from the admitted digest")
    if not re.fullmatch(r"(?:[0-9A-F]{40}|[0-9A-F]{64})", signer):
        raise ValueError("expected the full uppercase primary signing-key fingerprint")
    with TemporaryDirectory(prefix="writ-release-verify-") as directory:
        root = Path(directory)
        ring = root / "release.gpg"
        sig = root / "provenance.sig"
        ring.write_bytes(keyring)
        sig.write_bytes(signature)
        verifier = "/usr/bin/gpg" if sys.platform == "linux" else "gpg"
        result = subprocess.run(
            [verifier, "--no-options", "--batch", "--no-tty", "--homedir", directory,
             "--no-default-keyring", "--keyring", str(ring), "--no-auto-key-retrieve",
             "--disable-dirmngr", "--status-fd", "1", "--verify", str(sig), "-"],
            input=payload, capture_output=True, timeout=30, check=False,
        )
    # The private homedir has no agent keys, trust database, configuration or
    # network key lookup. The admitted primary fingerprint covers a signing subkey.
    status = [line.split() for line in result.stdout.splitlines() if line.startswith(b"[GNUPG:] ")]
    valid = [fields for fields in status if fields[1:2] == [b"VALIDSIG"]]
    refused = {b"EXPKEYSIG", b"EXPSIG", b"REVKEYSIG", b"KEYREVOKED", b"KEYEXPIRED",
               b"SIGEXPIRED", b"BADSIG", b"ERRSIG", b"NO_PUBKEY", b"FAILURE"}
    if (result.returncode or len(valid) != 1 or any(fields[1] in refused for fields in status)
            or len(valid[0]) != 12 or valid[0][9] not in (b"8", b"9", b"10")
            or valid[0][10] != b"00" or valid[0][11] != signer.encode("ascii")):
        raise ValueError("release provenance signature or signer refused")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="assembly inputs for prepare and verify")
    parser.add_argument("--files", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--profile", required=True, choices=("local", "enterprise"))
    parser.add_argument("--builder", required=True, help="independently expected assembly builder ID")
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("prepare")
    for mode in ("verify", "stage", "verify-stage", "select-image", "migration-preview"):
        verifier = modes.add_parser(mode)
        verifier.add_argument("--signature", required=True, type=Path)
        verifier.add_argument("--keyring", required=True, type=Path, help="current admitted OpenPGP public keyring")
        verifier.add_argument("--keyring-sha256", required=True)
        verifier.add_argument("--signer", required=True)
        if mode != "verify":
            verifier.add_argument("--stage-root", required=True, type=Path)
        if mode == "migration-preview":
            verifier.add_argument("--current-files", required=True, type=Path)
            verifier.add_argument("--current-archive", required=True, type=Path)
            verifier.add_argument("--tenant", required=True)
            verifier.add_argument("--project", required=True)
            verifier.add_argument("--data-export", nargs=3, metavar=("EXPORT", "COMMIT", "SHA256"))
        if mode in ("select-image", "migration-preview"):
            verifier.add_argument("--target", required=True)
            verifier.add_argument("--expected-current", required=True)
            verifier.add_argument("--expected-generation", required=True, type=int)
    args = parser.parse_args()
    try:
        files = _read_regular(args.files, BOM_LIMIT)
        if args.mode in ("prepare", "verify"):
            if args.root is None:
                parser.error("prepare and verify require --root")
            expected = statement(args.root, files, args.archive, source_commit=args.source_commit,
                                 profile=args.profile, builder=args.builder, expected_sha256=args.sha256)
        else:
            if args.root is not None:
                parser.error("image operations use --stage-root")
            expected = _statement(files, args.archive, args.source_commit, args.profile, args.builder, args.sha256)
        if args.mode != "prepare":
            verify_signature(expected, _read_regular(args.signature, 65536), _read_regular(args.keyring, BOM_LIMIT),
                             expected_keyring_sha256=args.keyring_sha256, signer=args.signer)
        if args.mode in ("stage", "verify-stage"):
            print(_stage_native(args.stage_root, files, args.archive, args.sha256, verify_only=args.mode == "verify-stage"))
        elif args.mode == "migration-preview":
            from native_image import migration_preview
            print(json.dumps(migration_preview(args, files), sort_keys=True))
        elif args.mode == "select-image":
            from native_image import select_image
            print(select_image(args.stage_root, files, args.archive, args.sha256, commit=args.source_commit,
                               profile=args.profile, target=args.target, previous=args.expected_current,
                               generation=args.expected_generation))
        else:
            sys.stdout.buffer.write(expected)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
