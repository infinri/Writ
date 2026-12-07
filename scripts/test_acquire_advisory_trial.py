"""Offline integrity and restart checks for the authenticated trial acquisition."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.request import Request


trial = runpy.run_path(str(Path(__file__).with_name("acquire-advisory-trial.py")))


class AdvisoryTrialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_both_version_and_checksum_must_match_reviewed_index(self):
        lock = self.root / "rsa.lock"
        record = self.root / "index" / trial["record_path"]("rsa")
        record.parent.mkdir(parents=True)
        checksum = "a" * 64
        package = ('[[package]]\nname="rsa"\nversion="0.10.0"\n'
                   'source="registry+https://github.com/rust-lang/crates.io-index"\n'
                   f'checksum="{checksum}"\n')
        lock.write_text(package)
        record.write_text(json.dumps({"name": "rsa", "vers": "0.10.0", "cksum": checksum, "yanked": False}))
        trial["verify_pins"](lock, self.root, {"rsa": "0.10.0"})
        for changed in (package.replace(checksum, "b" * 64),
                        package + package.replace("0.10.0", "0.10.0-rc.19")):
            lock.write_text(changed)
            with self.assertRaisesRegex(ValueError, "unexpected resolved pin"):
                trial["verify_pins"](lock, self.root, {"rsa": "0.10.0"})

    def test_archive_union_reuses_retained_data_and_verifies_official_delta(self):
        retained, output = self.root / "old", self.root / "new"
        for directory in (retained, output):
            (directory / "crates").mkdir(parents=True)

        def entry(name):
            checksum = sha256(name.encode()).hexdigest()
            return (f'[[package]]\nname="{name}"\nversion="1.0.0"\n'
                    'source="registry+https://github.com/rust-lang/crates.io-index"\n'
                    f'checksum="{checksum}"\n')

        for profile in ("root", "neo4j", "postgres"):
            directory = retained / profile
            directory.mkdir()
            (directory / "Cargo.lock").write_text(entry("old"))
        old = retained / "crates/old-1.0.0.crate"
        old.write_bytes(b"old")
        locks = []
        for profile, name in (("baseline", "base-only"), ("rsa", "old"), ("combined", "new")):
            lock = output / f"{profile}.lock"
            lock.write_text(entry(name))
            locks.append(lock)
        responses = {}
        for name in ("base-only", "new"):
            record = {"name": name, "vers": "1.0.0", "cksum": sha256(name.encode()).hexdigest(), "yanked": False}
            responses[f'https://index.crates.io/{trial["record_path"](name)}'] = json.dumps(record).encode()
            responses[f'https://static.crates.io/crates/{name}/{name}-1.0.0.crate'] = name.encode()

        def fetch(url, timeout):
            return BytesIO(responses.pop(url))

        with patch.dict(trial["acquire"].__globals__, urlopen=fetch):
            trial["acquire"](locks, retained, output)
        self.assertFalse(responses)
        self.assertEqual([r["name"] for r in json.loads((output / "archive-delta.json").read_text())],
                         ["base-only", "new"])
        self.assertFalse((output / "crates" / old.name).exists())
        old.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "retained archive disagrees"):
            trial["acquire"]([locks[1]], retained, output)

    def test_failure_does_not_publish_or_block_exact_retry(self):
        destination = self.root / "trial"

        def interrupt(stage):
            (stage / "baseline.lock").write_bytes(b"partial")
            raise OSError("interrupted")

        with self.assertRaisesRegex(OSError, "interrupted"):
            trial["publish_trial"](destination, interrupt)
        self.assertFalse(destination.exists())

        def finish(stage):
            sums = stage / "SHA256SUMS"
            sums.write_text("reviewed")
            return trial["digest"](sums)

        self.assertEqual(trial["publish_trial"](destination, finish), trial["digest"](destination / "SHA256SUMS"))
        with self.assertRaises(FileExistsError):
            trial["publish_trial"](destination, interrupt)
        self.assertEqual((destination / "SHA256SUMS").read_text(), "reviewed")

    def test_redirect_retains_authenticated_origin(self):
        redirect = trial["OfficialRedirect"]()
        request = Request("https://index.crates.io/3/r/rsa")
        for target in ("http://index.crates.io/3/r/rsa", "https://elsewhere.invalid/rsa"):
            with self.assertRaisesRegex(ValueError, "authenticated origin"):
                redirect.redirect_request(request, None, 302, "found", {}, target)
        accepted = redirect.redirect_request(request, None, 302, "found", {}, "https://index.crates.io/other")
        self.assertEqual(accepted.full_url, "https://index.crates.io/other")


if __name__ == "__main__":
    unittest.main()
