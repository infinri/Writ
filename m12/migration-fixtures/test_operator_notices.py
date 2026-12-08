from io import BytesIO
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest

from operator_notices import record_crate
from release_evidence import sha256


class OperatorSources(unittest.TestCase):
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
