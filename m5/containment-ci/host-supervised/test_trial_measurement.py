import copy
import hashlib
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from gate_evidence import DIGESTS, MANIFEST, REF, REPO
from measurement_fixture import measured_fixture
from trial_measurement import KEY_ARTIFACT, verified_measurement


class TrialMeasurementTest(unittest.TestCase):
    def test_refuses_key_substitution_signed_replays_and_altered_subject(self):
        facts = {key: "a" * width for key, width in DIGESTS.items()}
        parent = facts | dict(repo=REPO, ref=REF, pr=2, manifest_sha256=MANIFEST,
                              run_id="1" * 64, issued=100, expires=400)
        child = parent | {"run_id": "2" * 64, "image_sha256": "3" * 64}
        case = "P-JOB-DENY-CONTROL"
        with TemporaryDirectory() as directory:
            signed = measured_fixture(Path(directory), parent, child, case, {"pid": 3})
            pins = {KEY_ARTIFACT: hashlib.sha256(signed["public_key"].encode()).hexdigest()}
            self.assertEqual(verified_measurement(signed, case, parent, child, pins), {"pid": 3})
            for values in ((case, parent, child, {}), (case, parent, child, {KEY_ARTIFACT: "b" * 64}),
                           ("P-JOB-DENY-POSITIVE", parent, child, pins),
                           (case, parent, child | {"run_id": "3" * 64}, pins)):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    verified_measurement(signed, *values)
            altered = copy.deepcopy(signed)
            altered["statement"]["observation"]["pid"] = 4
            with self.assertRaises(subprocess.CalledProcessError):
                verified_measurement(altered, case, parent, child, pins)
