from pathlib import Path
import unittest

from service_cargo_bom import mapped_archives


class LinkMapTests(unittest.TestCase):
    def test_lld_retained_allocations(self):
        lines = """VMA LMA Size Align Out In Symbol
  100 100 a 1 .text
  100 100 4 1     /out/liblive.rlib(live.o):(.text)
  104 104 0 1     /out/libempty.rlib(empty.o):(.text)
  000 000 8 1 .debug_info
  000 000 8 1     /out/libdebug.rlib(debug.o):(.debug_info)
"""
        self.assertEqual(mapped_archives(iter(lines.splitlines())), {Path("/out/liblive.rlib")})

    def test_gnu_map_excludes_discarded_and_unallocated_sections(self):
        lines = """Archive member included to satisfy reference by file (symbol)
 .text 0x00000000 0x4 /out/libdiscard.rlib(discard.o)
Linker script and memory map
.rodata 0x00001100 0x84
 .rodata.one 0x00001120 0x04 /out/liblive.rlib(one.o)
.debug_info
 .info 0x00000000 0x8 /out/libdebug.rlib(debug.o)
"""
        self.assertEqual(mapped_archives(iter(lines.splitlines())), {Path("/out/liblive.rlib")})
        with self.assertRaisesRegex(ValueError, "map"):
            mapped_archives(iter(lines.splitlines()[:2]))
