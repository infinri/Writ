from pathlib import Path
import unittest

from service_runtime_bom import trace_diagnostic, traced_files


class RuntimeTraceTests(unittest.TestCase):
    def test_rejected_record_preserves_format_without_addresses_or_annotation_escapes(self):
        self.assertEqual(trace_diagnostic("\tlibfoo =>  (0xabcd)"), r"'\tlibfoo =>  (0xADDR)'")
        shown = trace_diagnostic("/home/runner/private-file %0A\x1b" + "x" * 320)
        for hidden in ("runner", "private-file", "%", "\x1b"):
            self.assertNotIn(hidden, shown)
        self.assertTrue(shown.endswith("..."))

    def test_correlates_loader_rows_to_the_observed_kernel_maps(self):
        installed = Path("/test/writ-serviced")
        loader = "/lib/ld-linux-aarch64.so.1"
        libc = "/lib/libc.so.6"
        bases = {str(Path(loader).resolve()): {0x1000}, str(Path(libc).resolve()): {0x2000},
                 str(installed): {0x4000}}
        evidence = {"binary_base": 0x4000, "vdso": 0x3000, "bases": bases, "mapped": set(bases),
                    "readonly_files": set()}
        libraries = [f"libc.so.6 => {libc} (0x2000)", f"{loader} (0x1000)"]
        for row in (" (0x3000)", "linux-vdso.so.1 (0x3000)"):
            for extra in ([], [" (0x4000)"]):
                self.assertEqual(traced_files(extra + [row] + libraries, "aarch64", installed, evidence),
                                 {libc: "libc.so.6", loader: None})
            for rows in ([row, "libbad => not found"], libraries, [row, *libraries[1:]],
                         [row, *libraries[:1]], [row, row, *libraries],
                         [row, " (0x5000)", *libraries], [row, "linux-vdso.so.1 (0x4000)", *libraries],
                         [row, libraries[0].replace("2000", "5000"), libraries[1]],
                         [row, "other-lib => /other/lib (0x5000)", *libraries]):
                with self.subTest(rows=rows), self.assertRaises(ValueError):
                    traced_files(rows, "aarch64", installed, evidence)

        rows = [" (0x3000)", *libraries]
        cache = "/etc/ld.so.cache"
        cached = {**evidence, "mapped": set(bases) | {cache}, "readonly_files": {cache}}
        self.assertEqual(traced_files(rows, "aarch64", installed, cached),
                         {libc: "libc.so.6", loader: None})
        for bad in ({**cached, "readonly_files": set()},
                    {**cached, "mapped": cached["mapped"] | {"/tmp/unlisted.so"}}):
            with self.assertRaisesRegex(ValueError, "kernel file mappings"):
                traced_files(rows, "aarch64", installed, bad)

    def test_missing_transitive_file_fails_closed(self):
        from service_runtime_bom import dependency_graph
        loader = "/lib/ld-linux-aarch64.so.1"
        installed = Path("/test/writ-serviced")
        tables = f"File: {installed}\n0x01 (NEEDED) Shared library: [libmissing.so.1]\nFile: {loader}"
        with self.assertRaisesRegex(ValueError, "DT_NEEDED"):
            dependency_graph(tables, installed, {loader: None}, loader)
