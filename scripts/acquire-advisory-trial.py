"""Resolve the reviewed Rust candidates on an authorized acquisition runner."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

TOOLS = Path(__file__).resolve().parents[1] / "m5/containment-ci/development"
registry = runpy.run_path(str(TOOLS / "resume-registry-handoff.py"))
digest = registry["digest"]
combined_crates = registry["combined_crates"]
record_path = registry["record_path"]


class OfficialRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        source = urlsplit(req.full_url)
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc != source.netloc:
            raise ValueError("registry redirect changed the authenticated origin")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


urlopen = build_opener(OfficialRedirect()).open


def verify_pins(lock, retained, pins):
    packages = combined_crates([lock])
    for name, version in pins.items():
        raw = (retained / "index" / record_path(name)).read_bytes()
        entries = [json.loads(line) for line in raw.splitlines()]
        reviewed = [r for r in entries if r["name"] == name and r["vers"] == version]
        if len(reviewed) != 1 or reviewed[0]["yanked"]:
            raise ValueError(f"missing reviewed registry pin: {name} {version}")
        selected = [(v, checksum) for n, v, checksum in packages if n == name]
        if selected != [(version, reviewed[0]["cksum"])]:
            raise ValueError(f"unexpected resolved pin or checksum for {name}: {lock.name}")


def acquire(locks, retained, output):
    packages = sorted(combined_crates(locks))
    reviewed = set(combined_crates([retained / profile / "Cargo.lock" for profile in registry["PROFILES"]]))
    delta = []
    records = {}
    for name, version, checksum in packages:
        filename = f"{name}-{version}.crate"
        old = retained / "crates" / filename
        if (name, version, checksum) in reviewed:
            if digest(old) != checksum:
                raise ValueError(f"retained archive disagrees with lock: {filename}")
            continue
        if name not in records:
            relative = record_path(name)
            with urlopen(f"https://index.crates.io/{relative}", timeout=60) as response:
                raw = response.read()
            records[name] = [json.loads(line) for line in raw.splitlines()]
            path = output / "index" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        selected = [r for r in records[name] if r["name"] == name and r["vers"] == version]
        if len(selected) != 1 or selected[0]["yanked"] or selected[0]["cksum"] != checksum:
            raise ValueError(f"invalid canonical index record: {filename}")
        destination = output / "crates" / filename
        with urlopen(f"https://static.crates.io/crates/{name}/{filename}", timeout=60) as response:
            with destination.open("xb") as stream:
                shutil.copyfileobj(response, stream)
        if digest(destination) != checksum:
            raise ValueError(f"canonical archive disagrees with lock: {filename}")
        delta.append({"name": name, "version": version, "sha256": checksum})
    (output / "archive-delta.json").write_text(json.dumps(delta, indent=2) + "\n")


def record_graphs(work, source, output, retained, original_shim):
    """Resolve the exact baseline and both lock trials using only the verified archive union."""
    vendor = work / "vendor"
    subprocess.run([sys.executable, str(TOOLS / "prepare-crates.py"), "vendor",
                    output / "baseline.lock", output / "crates", "--supplement", retained / "crates",
                    "--include-lock", output / "rsa.lock", "--include-lock", output / "combined.lock",
                    "--vendor-dir", vendor], check=True)
    home = work / "offline-home"
    home.mkdir()
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "verified"\n[source.verified]\n'
        f'directory = {json.dumps(str(vendor))}\n[net]\noffline = true\n'
    )
    env = dict(os.environ, CARGO_HOME=str(home), CARGO_NET_OFFLINE="true")
    shim = source / "m5/mcp-shim/Cargo.toml"
    # The gate canonicalizes workspace paths before hashing the feature graph.
    capture = """
import hashlib,json,runpy,sys
from pathlib import Path
gate = runpy.run_path("kernel/tools/check_deps.py")
directory = Path(sys.argv[1])
fingerprints = {}
for name, data in gate["shim_review_inputs"]().items():
    fingerprints[name] = hashlib.sha256(data).hexdigest()
    if name != "lock":
        (directory / (name + ".txt")).write_bytes(data)
(directory / "fingerprints.json").write_text(json.dumps(fingerprints, sort_keys=True, indent=2) + chr(10))
"""
    for profile in ("baseline", "rsa", "combined"):
        review = output / "graphs" / profile
        review.mkdir(parents=True)
        shutil.copyfile(output / f"{profile}.lock", source / "Cargo.lock")
        shim.write_text((output / "shim.toml").read_text() if profile == "combined" else original_shim)
        subprocess.run([sys.executable, "-B", "-c", capture, review], cwd=source, env=env, check=True)


def acquire_axe(output):
    version = "4.11.0"
    url = f"https://registry.npmjs.org/axe-core/{version}"
    with urlopen(url, timeout=60) as response:
        raw = response.read()
    record = json.loads(raw)
    filename = f"axe-core-{version}.tgz"
    tarball = f"https://registry.npmjs.org/axe-core/-/{filename}"
    if (record["name"] != "axe-core" or record["version"] != version
            or record["dist"]["tarball"] != tarball):
        raise ValueError("unexpected accessibility tool registry identity")
    directory = output / "axe-core"
    directory.mkdir()
    path = directory / filename
    with urlopen(tarball, timeout=60) as response, path.open("xb") as stream:
        shutil.copyfileobj(response, stream)
    with path.open("rb") as stream:
        checksum = base64.b64encode(hashlib.file_digest(stream, "sha512").digest()).decode("ascii")
    if record["dist"]["integrity"] != f"sha512-{checksum}":
        raise ValueError("axe-core archive differs from canonical npm integrity")
    (directory / "registry.json").write_bytes(raw)


def build_trial(repo, commit, retained, output):
    (output / "crates").mkdir()
    with TemporaryDirectory(prefix="writ-advisory-") as tmp:
        work = Path(tmp)
        archive = work / "source.tar"
        subprocess.run(["git", "archive", commit, "-o", str(archive)], cwd=repo, check=True)
        source = work / "source"
        with tarfile.open(archive) as refs:
            refs.extractall(source, filter="data")
        (output / "source-id").write_text(commit + "\n")
        shutil.copyfile(source / "Cargo.lock", output / "baseline.lock")

        # Keep the runner's reviewed cache, TLS/proxy configuration and offline policy.
        online = dict(os.environ, CARGO_REGISTRIES_CRATES_IO_PROTOCOL="sparse",
                      CARGO_REGISTRIES_CRATES_IO_INDEX="sparse+https://index.crates.io/")

        def update(package, version):
            subprocess.run(["cargo", "update", "-p", package, "--precise", version],
                           cwd=source, env=online, check=True)

        update("crypto-glue", "0.2.3")
        update("rsa", "0.10.0")
        rsa_lock = output / "rsa.lock"
        shutil.copyfile(source / "Cargo.lock", rsa_lock)
        pins = {"crypto-glue": "0.2.3", "rsa": "0.10.0"}
        verify_pins(rsa_lock, retained, pins | {"rmcp": "3.9.0"})
        shim = source / "m5/mcp-shim/Cargo.toml"
        original = shim.read_text()
        pin = 'rmcp = { version = "=3.9.0"'
        if original.count(pin) != 1:
            raise ValueError("unexpected shim manifest")
        shim.write_text(original.replace(pin, pin.replace("3.9.0", "3.12.1")))
        update("rmcp", "3.12.1")
        shutil.copyfile(shim, output / "shim.toml")
        combined_lock = output / "combined.lock"
        shutil.copyfile(source / "Cargo.lock", combined_lock)
        verify_pins(combined_lock, retained, pins | {"rmcp": "3.12.1"})
        acquire([output / "baseline.lock", rsa_lock, combined_lock], retained, output)
        record_graphs(work, source, output, retained, original)
    acquire_axe(output)
    files = sorted(p for p in output.rglob("*") if p.is_file())
    sums = output / "SHA256SUMS"
    sums.write_text("".join(f"{digest(p)}  ./{p.relative_to(output)}\n" for p in files))
    return digest(sums)


def publish_trial(destination, build):
    if os.path.lexists(destination):
        raise FileExistsError(f"output already exists: {destination}")
    with TemporaryDirectory(prefix=".writ-trial-", dir=destination.parent) as scratch:
        staged = Path(scratch) / "bundle"
        staged.mkdir(mode=0o700)
        checksum = build(staged)
        if os.path.lexists(destination):
            raise FileExistsError(f"output already exists: {destination}")
        staged.rename(destination)
    return checksum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("retained", type=Path, help="previously authenticated registry handoff")
    parser.add_argument("output", type=Path, help="new output directory")
    args = parser.parse_args()
    for tool in ("cargo", "rustc"):
        if not subprocess.check_output([tool, "--version"], text=True).startswith(f"{tool} 1.99.1 "):
            parser.error(f"expected {tool} 1.99.1")
    repo = TOOLS.parents[2]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    retained = args.retained.resolve(strict=True)
    expected = "27c234cc800a05ba45015ea71eebe8175339c67c32b6618dc5b8084d883378e1"
    if digest(retained / "SHA256SUMS") != expected:
        parser.error("retained registry manifest disagrees with the reviewed digest")
    subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=retained, check=True)
    output = args.output.absolute()
    checksum = publish_trial(output, lambda stage: build_trial(repo, commit, retained, stage))
    print(f"{checksum}  SHA256SUMS")


if __name__ == "__main__":
    main()
