import json
import unittest

from release_evidence import sha256
from service_cargo_bom import prop
from service_distribution_bom import distribute
from service_runtime_bom import dependency_graph


class ServiceDistributionTests(unittest.TestCase):
    def test_actual_elf_edges_are_attributed_to_the_declaring_file(self):
        loader = "/lib64/ld-linux-x86-64.so.2"
        binary, libc = "/usr/bin/writ-serviced", "/lib/libc.so.6"
        files = {loader: None, libc: "libc.so.6"}
        tables = (f"File: {binary}\n 0x1 (NEEDED) Shared library: [libc.so.6]\n"
                  f"File: {libc}\n 0xe (SONAME) Library soname: [libc.so.6]\n"
                  f" 0x1 (NEEDED) Shared library: [ld-linux-x86-64.so.2]\nFile: {loader}\n"
                  " 0xe (SONAME) Library soname: [ld-linux-x86-64.so.2]")
        graph = {row["ref"]: row["dependsOn"] for row in dependency_graph(tables, binary, files, loader)}
        self.assertEqual(graph, {"writ-serviced": sorted([loader, libc]), libc: [loader], loader: []})
        for invalid in (tables.replace("File: " + loader, "File: " + libc),
                        tables.replace("[ld-linux-x86-64.so.2]", "[unresolved]", 1)):
            with self.assertRaises(ValueError):
                dependency_graph(invalid, binary, files, loader)

    def test_cross_build_references_and_substituted_inventory_are_refused(self):
        loader = "/lib64/ld-linux-x86-64.so.2"
        commit, digest, target = "a" * 40, "b" * 64, "x86_64-unknown-linux-gnu"
        root = {"type": "file", "bom-ref": "writ-serviced", "name": "writ-serviced",
                "hashes": [{"alg": "SHA-256", "content": digest}]}
        base = {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1}
        build = {**base, "metadata": {"component": root, "properties": [
            prop("source:commit", commit), prop("cargo:target", target), prop("cargo:profile", "release")]},
                 "components": [{"bom-ref": "native/sqlite", "name": "SQLite", "type": "library"}]}
        runtime = {**base, "metadata": {"component": root, "properties": [
            prop("source:commit", commit), prop("target:architecture", "x86_64"),
            prop("runtime:coverage", "installed-service-and-resolved-elf-files")]},
                   "components": [{"bom-ref": loader, "name": loader, "type": "file", "hashes": root["hashes"]}],
                   "dependencies": [{"ref": "writ-serviced", "dependsOn": [loader]}, {"ref": loader, "dependsOn": []}]}
        cargo = json.dumps(build).encode()

        def compose(**overrides):
            elf = json.dumps(runtime).encode()
            args = dict(binary_sha256=digest, source_commit=commit, target=target,
                        build_sha256=sha256(cargo), runtime_sha256=sha256(elf))
            return distribute(cargo, elf, **(args | overrides))

        self.assertEqual(len(json.loads(compose())["components"]), 2)
        for change in ({"binary_sha256": "c" * 64}, {"source_commit": "c" * 40},
                       {"build_sha256": "c" * 64}, {"target": "aarch64-unknown-linux-gnu"}):
            with self.assertRaises(ValueError):
                compose(**change)
        runtime["dependencies"][0]["dependsOn"] = ["/unobserved"]
        with self.assertRaises(ValueError):
            compose()
