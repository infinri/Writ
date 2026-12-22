from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import unittest

from service_cargo_bom import allocated_sections, mapped_inputs, sqlite_component


class LinkMapTests(unittest.TestCase):
    def test_lld_retained_allocations(self):
        lines = """VMA LMA Size Align Out In Symbol
  100 100 a 1 .text
  100 100 4 1     /out/liblive.rlib(live.o):(.text)
  103 103 1 1     /usr/lib/Scrt1.o:(.text)
  104 104 0 1     /out/libempty.rlib(empty.o):(.text)
  104 104 4 1 .data
  104 104 4 1     libdata.a(data.o):(.data)
  000 000 8 1 .debug_info
  000 000 8 1     /usr/lib/discarded.o:(.debug_info)
  000 000 8 1     /out/libdebug.rlib(debug.o):(.debug_info)
"""
        actual = mapped_inputs(iter(lines.splitlines()), {".text", ".rodata", ".data"}, Path("/out"))
        self.assertEqual(actual, ({Path("/out/liblive.rlib"): {"live.o"}, Path("/out/libdata.a"): {"data.o"}}, {Path("/usr/lib/Scrt1.o")}))

    def test_gnu_map_excludes_discarded_and_unallocated_sections(self):
        lines = """Archive member included to satisfy reference by file (symbol)
 .text 0x00000000 0x4 /out/libdiscard.rlib(discard.o)
Linker script and memory map
.rodata 0x00001100 0x84
 .rodata 0x00001110 0x04 /usr/lib/crtbeginS.o
 .rodata.one 0x00001120 0x04 /out/liblive.rlib(one.o)
.debug_info
 .info 0x00000000 0x8 /out/libdebug.rlib(debug.o)
"""
        actual = mapped_inputs(iter(lines.splitlines()), {".text", ".rodata", ".data"}, Path("/out"))
        self.assertEqual(actual, ({Path("/out/liblive.rlib"): {"one.o"}}, {Path("/usr/lib/crtbeginS.o")}))
        with self.assertRaisesRegex(ValueError, "map"):
            mapped_inputs(iter(lines.splitlines()[:2]), {".text"}, Path("/out"))

    def test_allocated_section_flags(self):
        headers = """  [ 1] .text PROGBITS 00001000 001000 001000 00 AX 0 0 32
  [12] .data.rel.ro PROGBITS 00002000 002000 000010 00 WA 0 0 8
  [33] .debug_info PROGBITS 00000000 003000 001000 00 0 0 1
"""
        self.assertEqual(allocated_sections(headers), {".text", ".data.rel.ro"})
        with self.assertRaisesRegex(ValueError, "section"):
            allocated_sections("")

    def test_sqlite_identity_requires_the_exact_mapped_object_and_matching_header(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            obj, header = root / "sqlite3.o", root / "sqlite3.h"
            native, linked = root / "libsqlite3.a", root / "binding.rlib"
            source = root / "sqlite3.c"
            source.write_text('const char version[] = "3.54.1"; const char id[] = "source-identity";')
            subprocess.run(["cc", "-c", source, "-o", obj], check=True)
            header.write_text('#define SQLITE_VERSION "3.54.1"\n#define SQLITE_SOURCE_ID "source-identity"\n')
            for archive in (native, linked):
                subprocess.run(["ar", "rc", archive, obj], check=True)
            self.assertEqual(sqlite_component(linked, {"sqlite3.o"}, native, header)["version"], "3.54.1")
            with self.assertRaisesRegex(ValueError, "link map"):
                sqlite_component(linked, {"unused.o"}, native, header)
            header.write_text('#define SQLITE_VERSION "3.54.1"\n#define SQLITE_SOURCE_ID "different"\n')
            with self.assertRaisesRegex(ValueError, "header"):
                sqlite_component(linked, {"sqlite3.o"}, native, header)
            source.write_text('const char other[] = "changed";')
            subprocess.run(["cc", "-c", source, "-o", obj], check=True)
            subprocess.run(["ar", "r", native, obj], check=True)
            with self.assertRaisesRegex(ValueError, "archive"):
                sqlite_component(linked, {"sqlite3.o"}, native, header)
