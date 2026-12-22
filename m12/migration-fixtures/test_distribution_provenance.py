import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory

from assemble_distribution import assemble
from distribution_provenance import _statement

SCRIPT = Path(__file__).with_name("distribution_provenance.py")


@contextmanager
def disposable_signer(root):
    signing_home = root / "disposable-signer"
    signing_home.mkdir(mode=0o700)
    gpg = ["gpg", "--no-options", "--batch", "--homedir", str(signing_home)]
    try:
        subprocess.run([*gpg, "--passphrase", "", "--quick-generate-key", "Writ disposable test",
                        "ed25519", "sign", "1d"], capture_output=True, check=True)
        keys = subprocess.check_output([*gpg, "--with-colons", "--fingerprint"], stderr=subprocess.DEVNULL)
        signer = next(row.split(b":")[9].decode() for row in keys.splitlines() if row.startswith(b"fpr:"))
        ring = root / "public.gpg"
        ring.write_bytes(subprocess.check_output([*gpg, "--export", signer]))
        yield gpg, signer, ring
    finally:
        subprocess.run(["gpgconf", "--homedir", str(signing_home), "--kill", "gpg-agent"], capture_output=True)


class SignedDistribution(unittest.TestCase):
    def test_admitted_signer_and_exact_release_inputs(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            signer_root = Path(self.enterContext(TemporaryDirectory()))
            gpg, signer, ring = self.enterContext(disposable_signer(signer_root))
            stage = root / "stage"
            stage.mkdir()
            (stage / "service").write_bytes(b"selected build")
            (stage / "share" / "writ").mkdir(parents=True)
            (stage / "share" / "writ" / "NOTICE").write_bytes(b"terms")
            files = root / "files.json"
            files.write_text(json.dumps({"service": {
                "sha256": hashlib.sha256(b"selected build").hexdigest(), "mode": "0755"},
                "share/writ/NOTICE": {"sha256": hashlib.sha256(b"terms").hexdigest(), "mode": "0644"}}))
            archive = root / "writ.tar"
            assemble(stage, files.read_bytes(), archive)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            base = [sys.executable, "-B", str(SCRIPT), "--root", str(stage), "--files", str(files),
                    "--archive", str(archive), "--sha256", digest, "--source-commit", "1" * 40,
                    "--profile", "local", "--builder", "urn:writ:test:builder"]
            payload = subprocess.check_output([*base, "prepare"])
            self.assertEqual(json.loads(payload)["subject"], [{"name": "writ.tar", "digest": {"sha256": digest}}])
            sig = root / "release.sig"
            subprocess.run([*gpg, "--detach-sign", "--digest-algo", "SHA256", "--output", str(sig)],
                           input=payload, capture_output=True, check=True)
            verify = [*base, "verify", "--signature", str(sig), "--keyring", str(ring),
                      "--keyring-sha256", hashlib.sha256(ring.read_bytes()).hexdigest(), "--signer", signer]
            self.assertEqual(subprocess.check_output(verify), payload)
            for flag, other in (("--source-commit", "2" * 40), ("--profile", "enterprise"),
                                ("--builder", "urn:writ:test:other"), ("--signer", "F" * 40),
                                ("--keyring-sha256", "0" * 64)):
                with self.subTest(flag=flag):
                    altered = verify.copy()
                    altered[altered.index(flag) + 1] = other
                    result = subprocess.run(altered, capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, b"")
            private = root / "private"
            private.mkdir(mode=0o700)
            receiver = verify[:]
            del receiver[receiver.index("--root"):receiver.index("--root")+2]
            receiver[receiver.index("verify")] = "stage"
            receiver.extend(["--stage-root", str(private)])
            expected = private / digest
            for flag, value in (("--profile", "enterprise"), ("--source-commit", "2"*40),
                                ("--builder", "another"), ("--keyring-sha256", "f"*64), ("--signer", "F"*40)):
                changed = receiver.copy()
                changed[changed.index(flag)+1] = value
                self.assertNotEqual(subprocess.run(changed, capture_output=True).returncode, 0)
                self.assertEqual(list(private.iterdir()), [])
            # A valid test signature on inconsistent member metadata or an
            # archive with trailing inputs still cannot publish a directory.
            original_archive = archive.read_bytes()
            for malformed in (original_archive + bytes(10240), original_archive.replace(b"selected build", b"altered! build")):
                archive.write_bytes(malformed)
                changed = receiver.copy()
                pin = hashlib.sha256(malformed).hexdigest()
                changed[changed.index("--sha256") + 1] = pin
                wrong_signature = root / "malformed.sig"
                wrong_signature.unlink(missing_ok=True)
                changed[changed.index("--signature") + 1] = str(wrong_signature)
                wrong_statement = _statement(files.read_bytes(), archive, "1"*40, "local", "urn:writ:test:builder", pin)
                subprocess.run([*gpg, "--detach-sign", "--digest-algo", "SHA256", "--output", str(wrong_signature)],
                               input=wrong_statement, capture_output=True, check=True)
                self.assertNotEqual(subprocess.run(changed, capture_output=True).returncode, 0)
                self.assertEqual(list(private.iterdir()), [])
            archive.write_bytes(original_archive)
            with ThreadPoolExecutor(2) as pool:
                publications = list(pool.map(subprocess.check_output, (receiver, receiver)))
            self.assertEqual(publications, [os.fsencode(expected)+b"\n"]*2)
            readback = receiver.copy()
            readback[readback.index("stage")] = "verify-stage"
            self.assertEqual(subprocess.check_output(readback), publications[0])
            # A separately signed patch gets its own tree. The original
            # installation remains independently verifiable and runnable.
            (stage / "service").write_bytes(b"patched build")
            patch_file = root / "patch-files.json"
            patch_members = json.loads(files.read_bytes())
            patch_members["service"]["sha256"] = hashlib.sha256(b"patched build").hexdigest()
            patch_file.write_text(json.dumps(patch_members))
            patch_archive = root / "patch.tar"
            assemble(stage, patch_file.read_bytes(), patch_archive)
            patch_pin = hashlib.sha256(patch_archive.read_bytes()).hexdigest()
            patch_source = "4" * 40
            patch_sig = root / "patch.sig"
            patch_statement = _statement(patch_file.read_bytes(), patch_archive, patch_source, "local",
                                         "urn:writ:test:builder", patch_pin)
            subprocess.run([*gpg, "--detach-sign", "--digest-algo", "SHA256", "--output", str(patch_sig)],
                           input=patch_statement, capture_output=True, check=True)
            patch = receiver.copy()
            for flag, value in (("--files", patch_file), ("--archive", patch_archive), ("--sha256", patch_pin),
                                ("--source-commit", patch_source), ("--signature", patch_sig)):
                patch[patch.index(flag)+1] = str(value)
            patched = Path(subprocess.check_output(patch, text=True).strip())
            self.assertEqual(patched, private / patch_pin)
            self.assertEqual((patched / "service").read_bytes(), b"patched build")
            self.assertEqual(subprocess.check_output(readback), publications[0])
            (stage / "service").write_bytes(b"selected build")
            notice = expected / "share" / "writ" / "NOTICE"
            self.assertEqual(notice.read_bytes(), b"terms")
            self.assertEqual(notice.stat().st_mode & 0o777, 0o644)
            os.link(notice, root / "unexpected-link")
            self.assertNotEqual(subprocess.run(readback, capture_output=True).returncode, 0)
            (root / "unexpected-link").unlink()
            notice.parent.chmod(0o755)
            self.assertNotEqual(subprocess.run(readback, capture_output=True).returncode, 0)
            notice.parent.chmod(0o700)
            notice.rename(notice.with_name("unexpected"))
            self.assertNotEqual(subprocess.run(readback, capture_output=True).returncode, 0)
            notice.with_name("unexpected").rename(notice)
            installed = expected / "service"
            self.assertEqual(installed.stat().st_mode & 0o777, 0o755)
            installed.chmod(0o644)
            self.assertNotEqual(subprocess.run(readback, capture_output=True).returncode, 0)
            installed.chmod(0o755)
            extra = expected / "unexpected"
            extra.mkdir()
            self.assertNotEqual(subprocess.run(receiver, capture_output=True).returncode, 0)
            extra.rmdir()
            installed.unlink()
            installed.symlink_to(stage / "service")
            self.assertNotEqual(subprocess.run(readback, capture_output=True).returncode, 0)
            installed.unlink()
            os.mkfifo(installed, 0o755)
            self.assertNotEqual(subprocess.run(readback, capture_output=True, timeout=10).returncode, 0)
            installed.unlink()
            installed.write_bytes(b"modified build")
            installed.chmod(0o755)
            self.assertNotEqual(subprocess.run(receiver, capture_output=True).returncode, 0)
            self.assertEqual(installed.read_bytes(), b"modified build")
            with archive.open("ab") as stream:
                stream.write(b"substitution")
            result = subprocess.run(verify, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"delivered archive differs", result.stderr)

def exercise_native(args):
    """Use a temporary test signer for the assembled native job payload."""
    with TemporaryDirectory(prefix="writ-conventional-signer-") as scratch:
        root = Path(scratch)
        with disposable_signer(root) as (gpg, signer, ring):
            sig = root / "test.sig"
            subprocess.run([*gpg, "--detach-sign", "--digest-algo", "SHA256", "--output", str(sig),
                            str(args.statement)], capture_output=True, check=True)
            command = [sys.executable, "-B", str(SCRIPT), "--files", str(args.files), "--archive", str(args.archive),
                       "--sha256", args.sha256, "--source-commit", args.source_commit, "--profile", args.profile,
                       "--builder", args.builder]
            inputs = ["--signature", str(sig), "--signer", signer, "--keyring", str(ring),
                      "--keyring-sha256", hashlib.sha256(ring.read_bytes()).hexdigest(), "--stage-root", str(args.stage_root)]
            installed = subprocess.check_output([*command, "stage", *inputs])
            receiver = Path(installed.decode().strip()) / "m12/migration-fixtures/distribution_provenance.py"
            if args.target in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"):
                command = ["/usr/bin/python3", "-E", "-s", "-S", "-B", str(receiver), *command[3:]]
            readback = subprocess.check_output([*command, "verify-stage", *inputs])
            if installed != readback:
                raise ValueError("native signed readback returned a different staging location")
            if args.target:
                selected = subprocess.check_output([*command, "select-image", *inputs, "--target", args.target,
                                                     "--expected-generation", "0", "--expected-current", "empty"])
                if selected != installed:
                    raise ValueError("the selected software image differs from its verified native stage")
            sys.stdout.buffer.write(installed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Exercise private native staging with a temporary test signer.")
    for name in ("archive", "files", "statement", "stage-root"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("sha256", "source-commit", "builder"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--profile", choices=("local", "enterprise"), default="local")
    parser.add_argument("--target", help="also select the complete native software image for this target")
    exercise_native(parser.parse_args())
