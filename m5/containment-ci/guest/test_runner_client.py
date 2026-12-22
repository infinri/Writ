from io import BytesIO
import time
import unittest
from unittest.mock import Mock

from runner_client import CONTROL, HEADER, MAX_CONTROL, frame, read_reply


class RunnerClientFrameTest(unittest.TestCase):
    def reply(self, encoded, operation="status.receipt"):
        receiver = Mock()
        receiver.recv.side_effect = BytesIO(encoded).read
        return read_reply(receiver, operation, time.monotonic() + 1)

    def test_frames_count_payload_bytes_and_use_control_kind(self):
        encoded = frame({"op": "status.receipt", "idempotency_key": "é"})
        payload = b'{"idempotency_key":"\xc3\xa9","op":"status.receipt"}'
        self.assertEqual(encoded, HEADER.pack(len(payload), CONTROL) + payload)

    def test_receipt_and_service_refusal_shapes(self):
        pending = {"ok": True, "status": "unknown_reconcile"}
        self.assertEqual(self.reply(frame(pending)), pending)
        refused = {"ok": False, "error": "RECONCILIATION_REQUIRED"}
        self.assertEqual(self.reply(frame(refused), "effect.request"), refused)
        with self.assertRaisesRegex(ValueError, "unexpected service reply"):
            self.reply(frame(pending), "effect.request")

    def test_rejects_oversized_wrong_kind_truncated_and_duplicate_frames(self):
        for header in (HEADER.pack(MAX_CONTROL + 1, CONTROL), HEADER.pack(2, 0x02)):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "control frame"):
                self.reply(header)
        with self.assertRaises(EOFError):
            self.reply(HEADER.pack(2, CONTROL) + b"{")
        payload = b'{"ok":true,"ok":false,"status":"observed_success"}'
        with self.assertRaisesRegex(ValueError, "duplicate JSON field"):
            self.reply(HEADER.pack(len(payload), CONTROL) + payload)
