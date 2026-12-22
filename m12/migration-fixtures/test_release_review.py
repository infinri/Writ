from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import installed_release

from installed_release import stage_release, stage_reviewed_archive, verify_staged_release
from release_evidence import CATEGORIES, sha256
from release_review import package, produce, verify, verify_package
from staged_attestation import staged_attestation
from staged_bom import staged_bom


class ReleaseReviewTests(unittest.TestCase):
    def setUp(self):
        self.artifacts = {name: f"reviewed {name}".encode() for name in CATEGORIES}
        self.lockfile = b'version = 4\n[[package]]\nname = "writ"\nversion = "2.0.0"\n'
        source = "2" * 40
        self.export = json.dumps({"source_commit": source, "relationships": [], "records": [
            {"id": "legacy-approval", "kind": "approval", "tenant": "test", "project": "project"}
        ]}).encode()
        self.expected = {
            "candidate": {"source_commit": "1" * 40, "profile": "local",
                          "build_sha256": sha256(self.artifacts["code_artifact"])},
            "cargo": {"lock_sha256": sha256(self.lockfile), "toolchain": "1.99.1",
                      "target": "x86_64-unknown-linux-gnu"},
            "migration": {"source_commit": source, "source_sha256": sha256(self.export),
                          "tenant": "test", "project": "project"},
            "artifact_sha256": {name: sha256(raw) for name, raw in self.artifacts.items()},
        }
        self.inputs = dict(artifacts=self.artifacts, lockfile=self.lockfile, export=self.export)

    def binding(self):
        return json.dumps(self.expected, sort_keys=True).encode()

    def test_cyclonedx_inventory_binds_each_exact_staged_archive_member(self):
        release = package(self.binding(), **self.inputs)
        digest = sha256(release)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            stage = stage_release(root, release, expected_package_sha256=digest,
                                  bindings=self.binding(), **self.inputs)
            args = dict(expected_package_sha256=digest, created="2026-12-07T00:00:00Z")
            raw = staged_bom(root, **args)
            self.assertEqual(staged_bom(root, **args), raw)
            bom = json.loads(raw)
            self.assertEqual(bom["metadata"]["component"]["hashes"][0]["content"], digest)
            with tarfile.open(fileobj=BytesIO(release), mode="r:") as archive:
                expected = {member.name: (sha256(archive.extractfile(member).read()), member.size)
                            for member in archive}
            self.assertEqual({item["name"]: (item["hashes"][0]["content"],
                                             int(item["properties"][0]["value"]))
                              for item in bom["components"]}, expected)
            (stage / "code-artifact").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "differ from the reviewed package"):
                staged_bom(root, **args)

    def test_in_toto_statement_binds_the_exact_staged_inventory_and_archive(self):
        release = package(self.binding(), **self.inputs)
        digest = sha256(release)
        created = "2026-12-07T00:00:00Z"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            stage = stage_release(root, release, expected_package_sha256=digest,
                                  bindings=self.binding(), **self.inputs)
            bom = staged_bom(root, expected_package_sha256=digest, created=created)
            fixed = dict(expected_package_sha256=digest, created=created)
            derived = staged_attestation(root, bom, archive_name="writ-release.tar", **fixed)
            self.assertEqual(json.loads(derived), {
                "_type": "https://in-toto.io/Statement/v1",
                "subject": [{"name": "writ-release.tar", "digest": {"sha256": digest}}],
                "predicateType": "https://cyclonedx.org/bom",
                "predicate": json.loads(bom),
            })
            with self.assertRaisesRegex(ValueError, "filename"):
                staged_attestation(root, bom, archive_name="../release.tar", **fixed)
            with self.assertRaisesRegex(ValueError, "CycloneDX document differs"):
                staged_attestation(root, bom + b" ", archive_name="writ-release.tar", **fixed)

            bom_file = root / "staged.cdx.json"
            statement = root / "staged.intoto.json"
            bom_file.write_bytes(bom)
            argv = [sys.executable, "-B", str(Path(__file__).with_name("staged_attestation.py")),
                    "--stage-root", str(root), "--package-sha256", digest, "--created", created,
                    "--archive-name", "writ-release.tar", "--bom", str(bom_file)]
            statement.write_bytes(subprocess.check_output(argv))
            self.assertEqual(statement.read_bytes(), derived)
            subprocess.run([*argv, "--verify", str(statement)], check=True)
            refusal = subprocess.run([*argv, "--archive-name", "wrong.tar", "--verify", str(statement)],
                                     capture_output=True, check=False)
            self.assertEqual(refusal.returncode, 1)
            self.assertIn(b"in-toto Statement differs", refusal.stderr)

            (stage / "code-artifact").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "differ from the reviewed package"):
                staged_attestation(root, bom, archive_name="writ-release.tar", **fixed)

    def test_packet_binds_one_release_candidate_and_scoped_legacy_plan(self):
        packet = produce(self.binding(), **self.inputs)
        self.assertEqual(packet, produce(self.binding(), **self.inputs))
        output = json.loads(packet)
        self.assertEqual(output["release_evidence"]["candidate"], output["cargo_input_bom"]["candidate"])
        self.assertEqual(output["migration_plan"]["records"],
                         [{"legacy_id": "legacy-approval", "disposition": "archive"}])
        verify(packet, expected_packet_sha256=sha256(packet), bindings=self.binding(), **self.inputs)

    def test_rejects_repacked_packet_or_changed_bound_inputs(self):
        packet = produce(self.binding(), **self.inputs)
        self.expected["candidate"]["profile"] = "enterprise"
        changed = self.binding()
        with self.assertRaisesRegex(ValueError, "bound release"):
            verify(packet, expected_packet_sha256=sha256(packet), bindings=changed, **self.inputs)
        with self.assertRaisesRegex(ValueError, "reviewed digest"):
            verify(packet + b" ", expected_packet_sha256=sha256(packet), bindings=changed, **self.inputs)
        self.artifacts["rollback_procedure"] += b"!"
        with self.assertRaisesRegex(ValueError, "rollback_procedure"):
            produce(changed, **self.inputs)

    def test_cli_produces_and_checks_exact_review_bytes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            artifacts = root / "artifacts"
            artifacts.mkdir()
            for name, raw in self.artifacts.items():
                (artifacts / name).write_bytes(raw)
            bindings, lockfile, export, packet = (root / name for name in ("binding", "lock", "export", "packet"))
            for path, raw in ((bindings, self.binding()), (lockfile, self.lockfile), (export, self.export)):
                path.write_bytes(raw)
            argv = [sys.executable, "-B", str(Path(__file__).with_name("release_review.py")),
                    "--bindings", str(bindings), "--artifacts", str(artifacts),
                    "--lockfile", str(lockfile), "--export", str(export)]
            raw = subprocess.check_output([*argv, "produce"])
            packet.write_bytes(raw)
            subprocess.run([*argv, "verify", "--packet", str(packet),
                            "--packet-sha256", sha256(raw)], check=True)
            release = subprocess.check_output([*argv, "package"])
            packet.write_bytes(release)
            self.assertEqual(release, package(self.binding(), **self.inputs))
            subprocess.run([*argv, "verify-package", "--package", str(packet),
                            "--package-sha256", sha256(release)], check=True)
            stage_root = root / "staged"
            stage_root.mkdir(mode=0o700)
            stage_args = [*argv, "stage-package", "--package", str(packet),
                          "--package-sha256", sha256(release), "--stage-root", str(stage_root)]
            destination = stage_root.resolve() / sha256(release)
            for _ in range(2):
                self.assertEqual(subprocess.check_output(stage_args, text=True).strip(), str(destination))
            self.assertEqual((destination / "code-artifact").read_bytes(), self.artifacts["code_artifact"])
            packet.write_bytes(release + b"\0")
            rejected = subprocess.run(stage_args, text=True, capture_output=True)
            self.assertEqual(rejected.returncode, 1)
            self.assertEqual(rejected.stdout, "")
            self.assertIn("package differs from the reviewed digest", rejected.stderr)

    def test_package_contains_exact_build_and_release_metadata_with_fixed_headers(self):
        release = package(self.binding(), **self.inputs)
        verify_package(release, expected_package_sha256=sha256(release),
                       bindings=self.binding(), **self.inputs)
        packet = produce(self.binding(), **self.inputs)
        review = json.loads(packet)
        with tarfile.open(fileobj=BytesIO(release), mode="r:") as archive:
            self.assertEqual(archive.getnames(), [
                "Cargo.lock", "cargo-input-bom.json", "code-artifact", "release-evidence.json",
                "review-packet.sha256",
            ])
            for entry in archive:
                self.assertTrue(entry.isfile())
                self.assertEqual((entry.mode, entry.uid, entry.gid, entry.mtime), (0o644, 0, 0, 0))
            self.assertEqual(archive.extractfile("code-artifact").read(), self.artifacts["code_artifact"])
            self.assertEqual(archive.extractfile("Cargo.lock").read(), self.lockfile)
            self.assertEqual(json.load(archive.extractfile("cargo-input-bom.json")), review["cargo_input_bom"])
            self.assertEqual(json.load(archive.extractfile("release-evidence.json")), review["release_evidence"])
            self.assertEqual(archive.extractfile("review-packet.sha256").read().decode(), sha256(packet) + "\n")

    def test_package_rejects_unreviewed_bytes_even_with_a_new_digest(self):
        release = package(self.binding(), **self.inputs)
        changed = release + b"\0"
        with self.assertRaisesRegex(ValueError, "reviewed digest"):
            verify_package(changed, expected_package_sha256=sha256(release),
                           bindings=self.binding(), **self.inputs)
        with self.assertRaisesRegex(ValueError, "bound release inputs"):
            verify_package(changed, expected_package_sha256=sha256(changed),
                           bindings=self.binding(), **self.inputs)
        changed_export = self.export + b"\n"
        self.expected["migration"]["source_sha256"] = sha256(changed_export)
        with self.assertRaisesRegex(ValueError, "bound release inputs"):
            verify_package(release, expected_package_sha256=sha256(release),
                           bindings=self.binding(), **(self.inputs | {"export": changed_export}))

    def test_verifies_staged_bytes_with_only_the_reviewed_archive_digest(self):
        release = package(self.binding(), **self.inputs)
        expected = sha256(release)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            destination = stage_release(root, release, expected_package_sha256=expected,
                                        bindings=self.binding(), **self.inputs)
            verifier = Path(__file__).with_name("installed_release.py")
            argv = [sys.executable, "-B", str(verifier),
                    "--stage-root", str(root), "--package-sha256", expected]
            self.assertEqual(subprocess.check_output(argv, text=True).strip(), str(destination))
            build = destination / "code-artifact"
            original = build.read_bytes()
            build.write_bytes(bytes([original[0] ^ 1]) + original[1:])
            with self.assertRaisesRegex(ValueError, "bytes differ"):
                verify_staged_release(root, expected_package_sha256=expected)
            build.write_bytes(original)
            build.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "invalid metadata: code-artifact"):
                verify_staged_release(root, expected_package_sha256=expected)

    def test_reviewed_archive_cli_stages_without_private_inputs_and_replays(self):
        release = package(self.binding(), **self.inputs)
        expected = sha256(release)
        with TemporaryDirectory() as directory:
            root = Path(directory) / "staged"
            root.mkdir(mode=0o700)
            archive = root.parent / "release.tar"
            archive.write_bytes(release)
            verifier = Path(__file__).with_name("installed_release.py")
            command = [sys.executable, "-B", str(verifier), "--stage-root", str(root),
                       "--package-sha256", expected, "--stage-archive", str(archive)]
            destination = root.resolve() / expected
            with ThreadPoolExecutor(max_workers=2) as workers:
                outcomes = workers.map(lambda _: subprocess.check_output(command, text=True), range(2))
                self.assertEqual([item.strip() for item in outcomes], [str(destination)] * 2)
            self.assertEqual(list(root.iterdir()), [destination])
            self.assertEqual((destination / "code-artifact").read_bytes(), self.artifacts["code_artifact"])
            self.assertEqual(verify_staged_release(root, expected_package_sha256=expected), destination)

    def test_reviewed_archive_refuses_mismatch_and_noncanonical_bytes_before_publication(self):
        release = package(self.binding(), **self.inputs)
        with TemporaryDirectory() as directory:
            root = Path(directory) / "staged"
            root.mkdir(mode=0o700)
            archive = root.parent / "release.tar"
            archive.write_bytes(release)
            with self.assertRaisesRegex(ValueError, "differs from the reviewed digest"):
                stage_reviewed_archive(root, archive, expected_package_sha256="0" * 64)

            first = tarfile.TarInfo.frombuf(release[:tarfile.BLOCKSIZE], "ascii", "strict")
            first.mode = 0o755
            repacked = first.tobuf(format=tarfile.USTAR_FORMAT) + release[tarfile.BLOCKSIZE:]
            appended = release + bytes(tarfile.RECORDSIZE)
            for invalid, diagnostic in ((repacked, "noncanonical"), (appended, "bytes differ")):
                with self.subTest(diagnostic=diagnostic):
                    archive.write_bytes(invalid)
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        stage_reviewed_archive(root, archive, expected_package_sha256=sha256(invalid))
                    self.assertEqual(list(root.iterdir()), [])

    def test_reviewed_archive_retry_recovers_uncertain_publication(self):
        release = package(self.binding(), **self.inputs)
        expected = sha256(release)
        with TemporaryDirectory() as directory:
            root = (Path(directory) / "staged").resolve()
            root.mkdir(mode=0o700)
            archive = root.parent / "release.tar"
            archive.write_bytes(release)
            sync = installed_release._directory_sync

            def lose_publication_reply(path):
                if path == root:
                    raise OSError("injected staging-root sync failure")
                sync(path)

            with patch.object(installed_release, "_directory_sync", side_effect=lose_publication_reply):
                with self.assertRaisesRegex(OSError, "injected staging-root sync failure"):
                    stage_reviewed_archive(root, archive, expected_package_sha256=expected)

            destination = root / expected
            before = destination.stat()
            self.assertEqual(stage_reviewed_archive(root, archive, expected_package_sha256=expected), destination)
            self.assertEqual(destination.stat().st_ino, before.st_ino)
            self.assertEqual(list(root.iterdir()), [destination])

    def test_concurrent_stage_retries_verify_exact_files_and_refuse_tampering(self):
        release = package(self.binding(), **self.inputs)
        expected = sha256(release)
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def stage():
                return stage_release(root, release, expected_package_sha256=expected,
                                     bindings=self.binding(), **self.inputs)

            with ThreadPoolExecutor(max_workers=2) as workers:
                staged = list(workers.map(lambda _: stage(), range(2)))
            self.assertEqual(staged, [root / expected] * 2)
            self.assertEqual(list(root.iterdir()), [root / expected])
            build = staged[0] / "code-artifact"
            self.assertEqual(build.read_bytes(), self.artifacts["code_artifact"])
            self.assertEqual(stage(), staged[0])
            build.write_bytes(b"tampering")
            with self.assertRaisesRegex(ValueError, "code-artifact"):
                stage()
            self.assertEqual(build.read_bytes(), b"tampering")
            build.unlink()
            build.symlink_to(staged[0] / "Cargo.lock")
            with self.assertRaisesRegex(ValueError, "code-artifact"):
                stage()

    def test_staging_preserves_empty_destination_created_during_publication(self):
        release = package(self.binding(), **self.inputs)
        expected = sha256(release)
        publish = installed_release._publish_noreplace
        with TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / expected
            created = []

            def create_before_publish(stage, target):
                self.assertEqual(target, destination)
                target.mkdir(mode=0o700)
                created.append(target.stat().st_ino)
                return publish(stage, target)

            with patch.object(installed_release, "_publish_noreplace", side_effect=create_before_publish):
                with self.assertRaisesRegex(ValueError, "file inventory differs"):
                    stage_release(root, release, expected_package_sha256=expected,
                                  bindings=self.binding(), **self.inputs)
            self.assertEqual(created, [destination.stat().st_ino])
            self.assertEqual(list(destination.iterdir()), [])
            self.assertEqual(list(root.iterdir()), [destination])

    def test_staging_rejects_repacked_bytes_before_creating_files(self):
        release = package(self.binding(), **self.inputs) + b"\0"
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "bound release inputs"):
                stage_release(directory, release, expected_package_sha256=sha256(release),
                              bindings=self.binding(), **self.inputs)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_staging_and_exact_retry_require_private_directories(self):
        release = package(self.binding(), **self.inputs)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = dict(expected_package_sha256=sha256(release), bindings=self.binding(), **self.inputs)
            root.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "private release directory"):
                stage_release(root, release, **inputs)
            self.assertEqual(list(root.iterdir()), [])
            root.chmod(0o700)
            destination = stage_release(root, release, **inputs)
            destination.chmod(0o777)
            with self.assertRaisesRegex(ValueError, "private release directory"):
                stage_release(root, release, **inputs)
            self.assertEqual((destination / "code-artifact").read_bytes(), self.artifacts["code_artifact"])
            destination.chmod(0o700)
            (root / "alias").hardlink_to(destination / "code-artifact")
            with self.assertRaisesRegex(ValueError, "code-artifact"):
                stage_release(root, release, **inputs)
