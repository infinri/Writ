"""Exercise the advisory registration and process against synthetic input."""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


HOOK = Path(sys.argv.pop(1)).resolve()
PACKAGER = Path(__file__).with_name("package-hook.sh").resolve()


class AdvisoryHook(unittest.TestCase):
    def run_hook(self, arguments, data=b""):
        return subprocess.run(
            [HOOK, *arguments], input=data, capture_output=True, timeout=3, check=False
        )

    def payload(self, phase, path):
        return json.dumps(
            {
                "hook_event_name": phase,
                "tool_name": "Write",
                "tool_input": {"file_path": path, "content": "private fixture"},
                "cwd": "/different",
                "session_id": "claimed session",
            }
        ).encode()

    def test_registration_uses_literal_paths_and_both_native_phases(self):
        executable = "/opt/Writ tools/human's-hook"
        root = "/srv/Writ workspace"
        result = self.run_hook(["--registration", executable, root])
        self.assertEqual(result.returncode, 0)
        config = json.loads(result.stdout)
        self.assertEqual(config.keys(), {"hooks"})
        self.assertEqual(config["hooks"].keys(), {"PreToolUse", "PermissionRequest"})
        for matchers in config["hooks"].values():
            (matcher,) = matchers
            self.assertEqual(matcher["matcher"], "Write")
            (hook,) = matcher["hooks"]
            self.assertEqual(hook["type"], "command")
            self.assertEqual(hook["timeout"], 2)
            self.assertEqual(shlex.split(hook["command"]), [executable, "--observe", root])

        for invalid_root in ("relative", "/", "/srv/../etc", "/srv/$unexpected"):
            refused = self.run_hook(["--registration", executable, invalid_root])
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(refused.stdout, b"")

    def test_output_only_contains_advisory_relative_path_and_phase(self):
        for native, projected in [
            ("PreToolUse", "before_tool"),
            ("PermissionRequest", "permission_prompt"),
        ]:
            result = self.run_hook(
                ["--observe", "/srv/writ"], self.payload(native, "/srv/writ/é.md")
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertEqual(
                json.loads(result.stderr),
                {
                    "contract": "writ-native-write-observation/1",
                    "phase": projected,
                    "relative_path": "é.md",
                },
            )

    def test_package_publishes_the_binary_and_installation_registration_together(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            bundle = directory / "advisory bundle"
            executable = "/opt/Writ tools/human's-hook"
            root = "/srv/Writ workspace"

            def package(project_root):
                return subprocess.run(
                    ["bash", PACKAGER, HOOK, executable, project_root, bundle],
                    capture_output=True, timeout=3, check=False,
                )

            invalid = package("relative")
            self.assertNotEqual(invalid.returncode, 0)
            self.assertEqual(list(directory.iterdir()), [])
            result = package(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            staged_hook = bundle / "writ-claude-hook"
            registration = bundle / "registration.json"
            self.assertEqual(staged_hook.read_bytes(), HOOK.read_bytes())
            self.assertEqual(staged_hook.stat().st_mode & 0o777, 0o755)
            registered = self.run_hook(["--registration", executable, root]).stdout
            self.assertEqual(registration.read_bytes(), registered)
            self.assertEqual(registration.stat().st_mode & 0o777, 0o644)
            self.assertNotEqual(package("/different").returncode, 0)
            self.assertEqual(registration.read_bytes(), registered)
            self.assertEqual(list(directory.iterdir()), [bundle])

    def test_inputs_outside_the_advisory_contract_are_silent(self):
        for payload in [
            b"{",
            b"x" * 65537,
            self.payload("PostToolUse", "/srv/writ/a.md"),
            self.payload("PreToolUse", "/srv/writ-other/a.md"),
            self.payload("PreToolUse", "/srv/writ/../a.md"),
            self.payload("PreToolUse", "/different/a.md"),
        ]:
            result = self.run_hook(["--observe", "/srv/writ"], payload)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))


if __name__ == "__main__":
    unittest.main()
