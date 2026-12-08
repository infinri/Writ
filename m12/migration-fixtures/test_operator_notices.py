from io import BytesIO
import hashlib
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from subprocess import CompletedProcess

from operator_notices import record_crate
from release_evidence import sha256
from python_stdlib import optional_tk
from service_platform_notices import package_owners


class OperatorSources(unittest.TestCase):
    def test_service_ownership_requires_an_exact_attributable_spelling(self):
        canonical = Path("/usr/lib/unit/libc.so")
        legacy = Path("/lib/unit/libc.so")
        def resolve(path, strict=False):
            return canonical if path == legacy else path
        def query(command, **kwargs):
            matches = {str(canonical): "runtime:arm64", str(legacy): "runtime:arm64, other:arm64"}
            return CompletedProcess(command, 0, "".join(matches[p] + ": " + p + "\n" for p in command[2:]))
        with patch.object(Path, "resolve", resolve), patch("service_platform_notices.subprocess.run", side_effect=query) as dpkg:
            self.assertEqual(package_owners([legacy], batch=False), {str(legacy): "runtime:arm64"})
            self.assertTrue(all(len(call.args[0]) == 3 for call in dpkg.call_args_list))
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                package_owners([legacy], batch=True)

    def test_diverted_readline_alias_requires_an_independent_matching_package_file(self):
        for triple, arch in [("aarch64", "arm64"), ("x86_64", "amd64")]:
            canonical = Path(f"/usr/lib/{triple}-linux-gnu/libreadline.so.8.2")
            legacy = Path("/") / canonical.relative_to("/usr")
            owner = "libreadline8t64:" + arch
            status = (f"diversion by libreadline8t64 from: {legacy}\n"
                      f"diversion by libreadline8t64 to: {legacy}.usr-is-merged\n")
            claim = f"{owner}: {canonical}\n"
            content = b"installed readline"
            digest = hashlib.md5(content, usedforsecurity=False).hexdigest()
            file_record = f"{digest}  {str(canonical)[1:]}\n"
            for rows, hashes, actual, valid in [
                (status + claim, file_record, content, True),
                (status, file_record, content, False),
                (status + claim + f"other:{arch}: {canonical}\n", file_record, content, False),
                (status + claim, file_record.replace("usr/lib/", "lib/"), content, False),
                (status + claim, file_record, b"replaced", False),
            ]:
                with self.subTest(triple=triple, rows=rows, hashes=hashes, actual=actual), \
                     patch.object(Path, "resolve", lambda path, strict=False: canonical if path == legacy else path), \
                     patch.object(Path, "open", return_value=BytesIO(actual)), \
                     patch("service_platform_notices.subprocess.run", return_value=CompletedProcess([], 0, rows)), \
                     patch("service_platform_notices.subprocess.check_output", return_value=hashes):
                    if valid:
                        self.assertEqual(package_owners([canonical]), {str(canonical): owner})
                    else:
                        with self.assertRaises(ValueError):
                            package_owners([canonical])

    def test_only_unreachable_unobserved_tk_may_lack_a_library(self):
        with TemporaryDirectory() as tmp:
            operator = Path(tmp) / "command.py"
            tk = "/usr/lib/python3.12/lib-dynload/_tkinter.cpython-312.so"
            operator.write_text("pass")
            self.assertTrue(optional_tk(tk, [operator], [], set()))
            self.assertFalse(optional_tk(tk, [operator], [], {tk}))
            self.assertFalse(optional_tk(tk.replace("_tkinter", "_sqlite3"), [operator], [], set()))
            for source in ("def late_use(): import tkinter",
                           "import importlib as i\ni.import_module('tkinter')"):
                operator.write_text(source)
                self.assertFalse(optional_tk(tk, [operator], [], set()))

    def test_licence_material_and_source_match_the_locked_published_crate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "component-1.2.3.crate"
            buf = BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as archive:
                for name, data in [("Cargo.toml", b'[package]\nname="component"\nversion="1.2.3"\nlicense-file="doc/terms"'),
                                   ("doc/terms", b"declared terms"), ("NOTICE", b"component notice")]:
                    member = tarfile.TarInfo("component-1.2.3/" + name)
                    member.size = len(data)
                    archive.addfile(member, BytesIO(data))
            raw = buf.getvalue()
            source.write_bytes(raw)
            output = BytesIO()
            with tarfile.open(fileobj=output, mode="w") as archive:
                record = record_crate(archive, [root], "component", "1.2.3", sha256(raw))
                self.assertEqual(record["license_file"], "doc/terms")
                self.assertEqual(record["archive_notices"]["component-1.2.3/NOTICE"], sha256(b"component notice"))
                with self.assertRaisesRegex(ValueError, "differs from its source lock"):
                    record_crate(archive, [root], "component", "1.2.3", "0" * 64)
            output.seek(0)
            with tarfile.open(fileobj=output) as archive:
                self.assertEqual(archive.extractfile("notices/component-1.2.3/doc/terms").read(), b"declared terms")
                self.assertEqual(archive.extractfile("sources/component-1.2.3.crate").read(), raw)
