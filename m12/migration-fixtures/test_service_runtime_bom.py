from pathlib import Path
import unittest
from unittest.mock import patch

from service_runtime_bom import runtime_inventory, trace_diagnostic, traced_files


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
                   side_effect=[headers, "AT_SYSINFO_EHDR: 0xaabb\n\tlinux-vdso.so.1 (0xaabb)\n\tlibbad => not found\n"]):
            with self.assertRaisesRegex(ValueError, "loader line 3: .*libbad => not found"):
                runtime_inventory(Path("writ-serviced"), "aarch64", "a" * 40, "b" * 64)

    def test_same_process_auxiliary_identity_for_named_and_unnamed_rows(self):
        load = "/lib/ld-linux-aarch64.so.1"
        lib = "libc.so.6 => /lib/libc.so.6 (0x2000)"
        aux = ["AT_SYSINFO_EHDR: 0x3000", "AT_??? (0x1b): 0x21", "AT_PLATFORM: aarch64"]
        for row in ("\t (0x00003000)", "\tlinux-vdso.so.1 (0x3000)"):
            trace = aux + [row, lib, f"{load} (0x1000)"]
            self.assertEqual(traced_files(trace, "aarch64"), {load: None, "/lib/libc.so.6": "libc.so.6"})
            for invalid in (
                trace[1:], trace[:3] + trace[4:], trace[:-1], [trace[0]] + trace,
                [line.replace("0x3000", "0x0") if i == 0 else line for i, line in enumerate(trace)],
                aux + [row.replace("3000", "3001"), *trace[4:]],
                aux + [row, row, *trace[4:]], aux + [row, "\t (0x4000)", *trace[4:]],
                aux + [row, lib, "libc.so.6 => /other/libc.so.6 (0x2222)", trace[-1]],
                aux + [row, lib.replace("2000", "3000"), trace[-1]], [*trace, "AT_SYSINFO_EHDR: 0x3000"],
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    traced_files(invalid, "aarch64")

    def test_missing_transitive_file_fails_closed(self):
        loader = "/lib/ld-linux-aarch64.so.1"
        headers = f"[Requesting program interpreter: {loader}]"
        trace = f"AT_SYSINFO_EHDR: 0x2345\n\t (0x2345)\n\t{loader} (0x6789)\n"
        dynamic = "0x01 (NEEDED) Shared library: [libmissing.so.1]"
        with patch("service_runtime_bom.subprocess.check_output", side_effect=[headers, trace, dynamic]) as run:
            with self.assertRaisesRegex(ValueError, "DT_NEEDED"):
                runtime_inventory(Path("writ-serviced"), "aarch64", "a"*40, "b"*64)
        args, kwargs = run.call_args_list[1]
        self.assertEqual(args[0], [loader, "--list", Path("writ-serviced")])
        self.assertEqual(kwargs["env"]["LD_SHOW_AUXV"], "1")
