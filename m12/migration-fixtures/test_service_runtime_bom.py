from pathlib import Path
import unittest
from unittest.mock import patch

from service_runtime_bom import runtime_inventory, trace_diagnostic


class RuntimeTraceTests(unittest.TestCase):
    def test_rejected_record_preserves_format_without_addresses_or_annotation_escapes(self):
        self.assertEqual(trace_diagnostic("\tlibfoo =>  (0xabcd)"), r"'\tlibfoo =>  (0xADDR)'")
        shown = trace_diagnostic("/home/runner/private-file %0A\x1b" + "x" * 320)
        for hidden in ("runner", "private-file", "%", "\x1b"):
            self.assertNotIn(hidden, shown)
        self.assertTrue(shown.endswith("..."))

    def test_unresolved_record_fails_before_inventory_output(self):
        headers = "[Requesting program interpreter: /lib/ld-linux-aarch64.so.1]"
        with patch("service_runtime_bom.subprocess.check_output",
                   side_effect=[headers, "\tlinux-vdso.so.1 (0xaabb)\n\tlibbad => not found\n"]):
            with self.assertRaisesRegex(ValueError, "loader line 2: .*libbad => not found"):
                runtime_inventory(Path("writ-serviced"), "aarch64", "a" * 40, "b" * 64)
