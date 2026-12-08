import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest

from assemble_profile import INVENTORY, assemble_profile
from release_evidence import sha256


class ProfileAssemblyTests(unittest.TestCase):
    def test_shipped_files_and_external_provider_evidence_share_one_signed_inventory_input(self):
        with TemporaryDirectory() as scratch:
            stage = Path(scratch)
            (stage / INVENTORY).parent.mkdir(parents=True)
            inputs = {"bin/operator": b"product", "licences/NOTICE": b"reviewed notice"}
            for name in ("operator", "provider"):
                inputs[f"sbom/{name}.json"] = json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6",
                    "version": 1, "metadata": {"component": {"type": "application", "name": name}}}).encode()
            members = {}
            for path, data in inputs.items():
                file = stage / path
                file.parent.mkdir(exist_ok=True)
                file.write_bytes(data)
                members[path] = {"mode": "0755" if path.startswith("bin/") else "0644", "sha256": sha256(data)}
            operator = {"version": "2", "delivery": "shipped", "members": members,
                        "licence_materials": ["licences/NOTICE"], "licence_disposition": "See packaged terms",
                        "sbom": "sbom/operator.json"}
            external = {**operator, "delivery": "deployment-provided", "members": {}, "sbom": "sbom/provider.json"}
            review = {"contract": "writ-distribution-profile/1", "source_commit": "1" * 40, "profile": "enterprise",
                      "target": "x86_64-unknown-linux-gnu", "components": {"operator": operator, "provider": external}}
            destination = stage / "package.tar"

            def run(**overrides):
                raw = json.dumps(review).encode()
                (stage / INVENTORY).write_bytes(raw)
                params = dict(expected=sha256(raw), commit=review["source_commit"],
                              profile="enterprise", target=review["target"])
                return assemble_profile(stage, destination, **(params | overrides))

            files = json.loads(run())
            with tarfile.open(destination) as package:
                self.assertEqual(set(package.getnames()), {*inputs, INVENTORY})
                for member in package:
                    self.assertEqual(sha256(package.extractfile(member).read()), files[member.name]["sha256"])
            destination.unlink()
            for override in ({"expected": "2" * 64}, {"profile": "local"}, {"target": "aarch64-unknown-linux-gnu"}):
                with self.assertRaises(ValueError):
                    run(**override)
            external["members"] = members
            with self.assertRaisesRegex(ValueError, "ownership"):
                run()
            external["members"] = {}
            external["licence_materials"] = ["absent"]
            with self.assertRaisesRegex(ValueError, "absent"):
                run()
            external["licence_materials"] = ["licences/NOTICE"]
            (stage / external["sbom"]).write_bytes(b"substituted")
            with self.assertRaisesRegex(ValueError, "SBOM"):
                run()
            self.assertFalse(destination.exists())


def rehearse(prior_repo, prior_binary, candidate_repo, candidate_binary, target, evidence):
    """Run real compiler versions from successively selected, conventionally signed software images."""
    import subprocess
    import sys
    from distribution_provenance import _statement
    from test_distribution_provenance import disposable_signer, SCRIPT

    evidence.mkdir(mode=0o700)
    with TemporaryDirectory(prefix="writ-patch-drill-") as tmp:
        root = Path(tmp)
        image = root / "installed"
        image.mkdir(mode=0o700)
        with disposable_signer(root) as (gpg, signer, ring):
            versions = []
            for label, repo, binary in (("prior", prior_repo, prior_binary), ("candidate", candidate_repo, candidate_binary)):
                source = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
                local = root / label
                (local / "bin").mkdir(parents=True)
                (local / INVENTORY).parent.mkdir(parents=True)
                binary_bytes = binary.read_bytes()
                bom = {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1, "metadata": {"component": {
                    "type": "application", "name": "writ-policy-compile", "version": source,
                    "hashes": [{"alg": "SHA-256", "content": sha256(binary_bytes)}]}}}
                data = {"bin/writ-policy-compile": binary_bytes, "compiler.cdx.json": json.dumps(bom).encode()}
                for name in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
                    data[name] = subprocess.check_output(["git", "-C", repo, "show", source + ":" + name])
                manifest = {"contract": "writ-distribution-profile/1", "source_commit": source, "profile": "local",
                            "target": target, "components": {"writ-policy-compile": {
                                "version": source, "delivery": "shipped", "sbom": "compiler.cdx.json",
                                "licence_disposition": "Disposable software-image drill",
                                "licence_materials": ["LICENSE", "THIRD-PARTY-NOTICES.md"],
                                "members": {path: {"mode": "0755" if path.startswith("bin/") else "0644",
                                                   "sha256": sha256(raw)} for path, raw in data.items()}}}}
                for path, raw in data.items():
                    (local / path).write_bytes(raw)
                raw = json.dumps(manifest).encode()
                (local / INVENTORY).write_bytes(raw)
                archive = local / "delivery.tar"
                files = assemble_profile(local, archive, expected=sha256(raw), commit=source, profile="local", target=target)
                listing = local / "files.json"
                listing.write_bytes(files)
                digest = sha256(archive.read_bytes())
                sig = local / "test.sig"
                builder = "urn:writ:conventional-patch-drill"
                payload = _statement(files, archive, source, "local", builder, digest)
                subprocess.run([*gpg, "--detach-sign", "--digest-algo", "SHA256", "--output", sig],
                               input=payload, capture_output=True, check=True)
                cmd = [sys.executable, "-B", SCRIPT, "--files", listing, "--archive", archive,
                       "--sha256", digest, "--source-commit", source, "--profile", "local", "--builder", builder]
                public = ["--stage-root", image, "--signature", sig, "--signer", signer, "--keyring", ring,
                          "--keyring-sha256", sha256(ring.read_bytes())]
                subprocess.run([*cmd, "stage", *public], stdout=subprocess.PIPE, check=True)
                versions.append((digest, [*cmd, "select-image", *public, "--target", target], repo, sha256(binary_bytes)))
            if versions[0][3] == versions[1][3]:
                raise ValueError("compiler drill requires two distinct executable builds")
            previous = "empty"
            summary = []
            for generation, (label, version) in enumerate(zip(("before", "patched", "restored"),
                                                               (versions[0], versions[1], versions[0]))):
                digest, cmd, repo, binary_digest = version
                invocation = [*cmd, "--expected-current", previous, "--expected-generation", str(generation)]
                path = Path(subprocess.check_output(invocation, text=True).strip())
                if path != image / digest or Path(subprocess.check_output(invocation, text=True).strip()) != path:
                    raise ValueError("software image retry differs")
                if sha256((path / "bin/writ-policy-compile").read_bytes()) != binary_digest:
                    raise ValueError("selected executable differs from the built compiler")
                fixtures = repo / "m6/compiler/fixtures"
                result = subprocess.check_output([path / "bin/writ-policy-compile", fixtures / "deny.input.json"])
                compiled = json.loads(result)
                if (compiled["status"] != "accepted_offline" or compiled["runtime_authority"] is not False
                        or compiled["bundle_digest"] != json.loads((fixtures / "deny.seal.json").read_bytes())["bundle_digest"]):
                    raise ValueError("installed compiler did not reproduce the reviewed seal")
                summary.append({"step": label, "selection": json.loads((image / "image-selection.json").read_bytes()),
                                "binary_sha256": binary_digest, "output_sha256": sha256(result)})
                previous = digest
            if summary[0]["output_sha256"] != summary[2]["output_sha256"]:
                raise ValueError("rolled back compiler output differs")
            stale = subprocess.run([*versions[1][1], "--expected-current", versions[0][0], "--expected-generation", "1"],
                                   capture_output=True)
            if stale.returncode == 0 or json.loads((image / "image-selection.json").read_bytes()) != summary[-1]["selection"]:
                raise ValueError("stale patch selected after rollback")
            (evidence / "image-drill.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    import argparse
    cli = argparse.ArgumentParser(description=rehearse.__doc__)
    for name in ("prior-repo", "prior-binary", "candidate-repo", "candidate-binary", "evidence"):
        cli.add_argument("--" + name, type=Path, required=True)
    cli.add_argument("--target", required=True)
    rehearse(**vars(cli.parse_args()))
