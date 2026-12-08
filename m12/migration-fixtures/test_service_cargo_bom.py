from pathlib import Path
import unittest

from service_cargo_bom import allocated_sections, mapped_archives


class LinkMapTests(unittest.TestCase):
    def test_lld_retained_allocations(self):
        lines = """VMA LMA Size Align Out In Symbol
  100 100 a 1 .text
  100 100 4 1     /out/liblive.rlib(live.o):(.text)
  104 104 0 1     /out/libempty.rlib(empty.o):(.text)
  104 104 4 1 .data
  104 104 4 1     libdata.a(data.o):(.data)
  000 000 8 1 .debug_info
  000 000 8 1     /out/libdebug.rlib(debug.o):(.debug_info)
"""
        self.assertEqual(mapped_archives(iter(lines.splitlines()), {".text", ".rodata", ".data"}, Path("/out")), {Path("/out/liblive.rlib"), Path("/out/libdata.a")})

    def test_gnu_map_excludes_discarded_and_unallocated_sections(self):
        lines = """Archive member included to satisfy reference by file (symbol)
 .text 0x00000000 0x4 /out/libdiscard.rlib(discard.o)
Linker script and memory map
.rodata 0x00001100 0x84
 .rodata.one 0x00001120 0x04 /out/liblive.rlib(one.o)
.debug_info
 .info 0x00000000 0x8 /out/libdebug.rlib(debug.o)
"""
        self.assertEqual(mapped_archives(iter(lines.splitlines()), {".text", ".rodata", ".data"}, Path("/out")), {Path("/out/liblive.rlib")})
        with self.assertRaisesRegex(ValueError, "map"):
            mapped_archives(iter(lines.splitlines()[:2]), {".text"}, Path("/out"))

    def test_allocated_section_flags(self):
        headers = """  [ 1] .text PROGBITS 00001000 001000 001000 00 AX 0 0 32
  [12] .data.rel.ro PROGBITS 00002000 002000 000010 00 WA 0 0 8
  [33] .debug_info PROGBITS 00000000 003000 001000 00 0 0 1
"""
        self.assertEqual(allocated_sections(headers), {".text", ".data.rel.ro"})
        with self.assertRaisesRegex(ValueError, "section"):
            allocated_sections("")
