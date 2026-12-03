"""Check that the acquisition lock preserves the approved roots and URLs."""

import copy
from pathlib import Path
import runpy
import unittest

wheel_lock = runpy.run_path(str(Path(__file__).with_name("prepare-wheel-lock.py")))["wheel_lock"]
ROOT = ("Tantivy", "0.25.0")


def wheel(name, version):
    return {
        "download_info": {
            "url": f"https://files.pythonhosted.org/packages/{name}-{version}-py3-none-any.whl",
            "archive_info": {"hashes": {"sha256": "1" * 64}},
        },
        "metadata": {"name": name, "version": version},
    }


class WheelLockTests(unittest.TestCase):
    def test_pins_roots_and_other_resolved_packages(self):
        report = {"install": [wheel(*ROOT), wheel("Some_Dep", "1.2")]}
        result = wheel_lock(report, [ROOT])
        self.assertEqual(result.splitlines(), [
            f"some-dep==1.2 --hash=sha256:{'1' * 64}",
            f"tantivy==0.25.0 --hash=sha256:{'1' * 64}",
        ])

    def test_refuses_missing_and_changed_roots(self):
        for wheels in ([], [wheel("tantivy", "0.26.0")]):
            with self.assertRaises(ValueError):
                wheel_lock({"install": wheels}, [ROOT])

    def test_refuses_source_substitution_and_canonical_duplicate(self):
        for url in ("https://mirror.invalid/tantivy.whl",
                    "https://files.pythonhosted.org/tantivy.tar.gz"):
            entry = copy.deepcopy(wheel(*ROOT))
            entry["download_info"]["url"] = url
            with self.assertRaises(ValueError):
                wheel_lock({"install": [entry]}, [ROOT])
        with self.assertRaises(ValueError):
            wheel_lock({"install": [wheel(*ROOT), wheel("tantivy", "0.25.0")]}, [ROOT])
