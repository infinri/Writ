import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from verify_readback import BOOTSTRAP, MAX_REQUEST, TRIAL, verify


def document(value):
    return (json.dumps(value, indent=2) + "\n").encode()


def response(request_bytes, contract, **value):
    return (
        json.dumps(
            {
                "contract": contract,
                "request_digest": "sha256:" + hashlib.sha256(request_bytes).hexdigest(),
                **value,
            }
        )
        + "\n"
    ).encode()


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        self.bootstrap = b'{"contract":"writ-bootstrap-status/1","subject":"trial-admin"}\n'
        self.trial = {
            "contract": TRIAL,
            "kind": "approval",
            "tenant": "trial-tenant",
            "project": "trial-project",
            "id": "trial-record",
            "fingerprint": "sha256:" + "a" * 64,
        }

    def test_bootstrap_binds_a_single_line_without_the_terminator(self):
        result = response(self.bootstrap[:-1], "writ-bootstrap-status-result/1", sequence="42")
        self.assertEqual(verify(self.bootstrap, result)["sequence"], "42")
        for changed in (
            self.bootstrap.replace(b"trial-admin", b"other-admin"),
            self.bootstrap[:-1],
            self.bootstrap + self.bootstrap,
            document({"contract": BOOTSTRAP, "subject": "trial-admin"}),
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                verify(changed, result)
        result = response(self.bootstrap, "writ-bootstrap-status-result/1", sequence="42")
        with self.assertRaises(ValueError):
            verify(self.bootstrap, result)

    def test_trial_binds_complete_file_with_formatting_and_respects_outcome_kind(self):
        approval = document(self.trial)
        result = response(approval, "writ-trial-readback-result/1", outcome="denied")
        self.assertEqual(verify(approval, result)["outcome"], "denied")
        with self.assertRaises(ValueError):
            verify(approval.rstrip(), result)

        signoff = document(dict(self.trial, kind="signoff"))
        status = {"expires_at": "2026-12-03T15:00:00.01Z", "consumed": False, "revoked": True}
        result = response(signoff, "writ-trial-readback-result/1", outcome=status)
        self.assertEqual(verify(signoff, result)["outcome"], status)
        for invalid in ("approved", dict(status, consumed=0), dict(status, actor="retained")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                verify(signoff, response(signoff, "writ-trial-readback-result/1", outcome=invalid))

    def test_null_result_and_bounded_closed_records(self):
        trial = document(self.trial)
        result = response(trial, "writ-trial-readback-result/1", outcome=None)
        self.assertIsNone(verify(trial, result)["outcome"])
        for invalid in (result + result, result[:-1], result.replace(b"null", b"null, \"outcome\": null")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                verify(trial, invalid)
        with self.assertRaises(ValueError):
            verify(trial.ljust(MAX_REQUEST + 1), result)
        for sequence in (0, "042", "18446744073709551616"):
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                verify(self.bootstrap, response(self.bootstrap[:-1], "writ-bootstrap-status-result/1", sequence=sequence))

    def test_operator_command_reports_mismatch_without_private_input(self):
        tool = Path(__file__).with_name("verify_readback.py")
        result = response(self.bootstrap[:-1], "writ-bootstrap-status-result/1", sequence="42")
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / "request"
            request.write_bytes(self.bootstrap)
            args = [sys.executable, "-B", str(tool), str(request)]
            completed = subprocess.run(args, input=result, capture_output=True, check=True)
            self.assertEqual(json.loads(completed.stdout)["sequence"], "42")
            request.write_bytes(self.bootstrap.replace(b"trial-admin", b"other-admin"))
            incomplete = subprocess.run(args, input=result, capture_output=True, check=False)
            self.assertEqual(incomplete.returncode, 2)
            self.assertEqual(incomplete.stdout, b"")
            self.assertNotIn(b"other-admin", incomplete.stderr)


if __name__ == "__main__":
    unittest.main()
