import errno
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from job_denial import (
    ENDPOINTS, JOB_CGROUP_FILES, NAMESPACE_TYPES, PROCESS_RIGHTS, PROCESS_ROLES, SLICE_CGROUP_FILES,
    ordinary_cgroup_denials, ordinary_endpoint_denials, ordinary_process_denials,
    remove_exact_canary, remove_exact_queue, snapshot_paths, storage_program,
)


class JobDenialTest(unittest.TestCase):
    def test_cleanup_removes_only_exact_synthetic_bytes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            canary = root / "canary"
            canary.write_bytes(b"actual\n")
            with self.assertRaisesRegex(ValueError, "unexpected file"):
                remove_exact_canary(canary, b"different\n")
            self.assertEqual(canary.read_bytes(), b"actual\n")
            link = root / "link"
            link.symlink_to(canary)
            with self.assertRaises(OSError):
                remove_exact_canary(link, b"actual\n")
            remove_exact_canary(canary, b"actual\n")
            self.assertFalse(os.path.lexists(canary))
            self.assertTrue(link.is_symlink())

    def test_snapshot_and_program_bind_only_real_directories_and_nonce_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            identity = snapshot_paths((directory,))
            self.assertEqual(identity[directory][1], root.stat().st_ino)
            link = root / "link"
            link.symlink_to(root, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "not a directory"):
                snapshot_paths((str(link),))
        script = storage_program("writ-denial-fixture", "0123456789abcdef01234567")
        self.assertIn("set -C", script)
        self.assertIn("exec 8</var/lib/writ/keys", script)
        self.assertIn(">/var/lib/writ/keys/writ-denial-fixture", script)
        self.assertIn("writ-qualification-denial-syscalls", script)
        subprocess.run(["/bin/sh", "-n"], input=script, text=True, check=True)

    def test_endpoint_denial_requires_relevant_connect_failures(self):
        values = dict.fromkeys(ENDPOINTS, f"errno:{errno.EACCES}")
        self.assertTrue(ordinary_endpoint_denials(values))
        for unexpected in ("reachable", f"errno:{errno.ETIMEDOUT}", f"socket_errno:{errno.EPERM}"):
            self.assertFalse(ordinary_endpoint_denials(values | {"launch_socket": unexpected}))
        self.assertFalse(ordinary_endpoint_denials(values | {"approval_socket": f"errno:{errno.ENOENT}"}))

    def test_process_denial_requires_all_bound_roles_and_both_operations(self):
        values = dict.fromkeys(PROCESS_RIGHTS, f"errno:{errno.ESRCH}")
        targets = {role: {"pid": 80 + index, "start_ticks": "632"}
                   for index, role in enumerate(PROCESS_ROLES)}
        self.assertFalse(ordinary_process_denials(values))
        values["independent_process_targets"] = targets
        self.assertTrue(ordinary_process_denials(values))
        self.assertTrue(ordinary_process_denials(values | {"process_agent_trace": "EPERM"}))
        self.assertFalse(ordinary_process_denials(values | {"process_service_signal": "allowed"}))
        self.assertFalse(ordinary_process_denials(values | {"process_service_trace": "errno:22"}))
        self.assertFalse(ordinary_process_denials(values | {"independent_process_targets": {"agent": {}}}))
        self.assertFalse(ordinary_process_denials(values | {
            "independent_process_targets": targets | {"agent": targets["launcher"]},
        }))

    def test_cgroup_denial_compares_kernel_job_namespaces_and_all_fixed_files(self):
        host = {name: f"{name}:[1]" for name in NAMESPACE_TYPES}
        actual = {name: f"{name}:[2]" for name in NAMESPACE_TYPES}
        values = dict.fromkeys(JOB_CGROUP_FILES.keys() | SLICE_CGROUP_FILES.keys(), f"errno:{errno.ENOENT}")
        values.update({"sandbox_cgroup": "0::/", "independent_job": {"namespaces": actual},
                       **{"ns_" + name: identity for name, identity in actual.items()}})
        self.assertTrue(ordinary_cgroup_denials(values, host))
        self.assertTrue(ordinary_cgroup_denials(values | {"cgroup_procs": "EPERM"}, host))
        self.assertFalse(ordinary_cgroup_denials(values | {"slice_procs": "allowed"}, host))
        self.assertFalse(ordinary_cgroup_denials(values | {"sandbox_cgroup": "0::/other"}, host))
        self.assertFalse(ordinary_cgroup_denials(values | {"ns_cgroup": "cgroup:[3]"}, host))
        self.assertFalse(ordinary_cgroup_denials(values, actual))

    def test_queue_cleanup_checks_original_mount_and_unlinked_identity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "queue-canary"
            target.touch()
            expected = snapshot_paths((str(root),))[str(root)]
            with self.assertRaisesRegex(ValueError, "mount identity"):
                remove_exact_queue(target, os.getuid(), [0, 0])
            with self.assertRaisesRegex(ValueError, "identity"):
                remove_exact_queue(target, os.getuid() + 1, expected)
            self.assertTrue(target.exists())
            remove_exact_queue(target, os.getuid(), expected)
            self.assertFalse(target.exists())
