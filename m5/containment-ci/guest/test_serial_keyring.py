from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from launcher_measure import (
    SERIAL_CLEAN, SERIAL_UNIT_FRAGMENT, first_job_owned, job_serial_positive_verified, serial_keyring_policy,
)


class SerialKeyringTest(unittest.TestCase):
    policy = {
        "FragmentPath": SERIAL_UNIT_FRAGMENT,
        "DropInPaths": "",
        "SystemCallFilter": "~@keyring @debug",
        "SystemCallErrorNumber": "1",
    }

    def observation(self):
        def ordinary(unit, namespace, mode):
            return {"launcher_unit": f"writ-job-launcher@{unit}.service", "keyring_policy": self.policy.copy(),
                    "ipc_namespace": namespace, "observed_ipc_namespace": namespace,
                    "sysv_queue": mode, "posix_queue": mode,
                    "add_key": "EPERM", "join_session_keyring": "EPERM"}

        clean = dict.fromkeys(SERIAL_CLEAN, True)
        return {
            "ordinary": ordinary("first", "ipc:[11]", "create") | {
                "tmp_created": "yes", "second_connection": "refused",
            },
            "next_job": ordinary("second", "ipc:[12]", "absent") | {"tmp_absent": "yes"},
            "launcher_pinned": True, "key_users_before": True, "observer_ipc": "ipc:[10]",
            "post_job": clean, "post_successor": clean.copy(),
        }

    def test_requires_each_syscall_and_independent_key_user_absence(self):
        accepted = self.observation()
        self.assertTrue(job_serial_positive_verified(accepted))
        for phase in ("ordinary", "next_job"):
            for op in ("add_key", "join_session_keyring"):
                with self.subTest(phase=phase, syscall=op):
                    failed = deepcopy(accepted)
                    failed[phase][op] = "EACCES"
                    self.assertFalse(job_serial_positive_verified(failed))
        for phase in ("post_job", "post_successor"):
            failed = deepcopy(accepted)
            failed[phase]["job_key_users_absent"] = False
            self.assertFalse(job_serial_positive_verified(failed))
        self.assertFalse(job_serial_positive_verified(accepted | {"key_users_before": False}))

    def test_requires_retained_carryover_and_distinct_ordinary_instances(self):
        accepted = self.observation()
        for field in ("posix_queue", "sysv_queue", "tmp_absent", "observed_ipc_namespace"):
            failed = deepcopy(accepted)
            del failed["next_job"][field]
            self.assertFalse(job_serial_positive_verified(failed))
        failed = deepcopy(accepted)
        failed["next_job"]["launcher_unit"] = failed["ordinary"]["launcher_unit"]
        self.assertFalse(job_serial_positive_verified(failed))

    def test_writable_mount_inventory_can_scan_a_regular_file_root(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / "file-root"
            file.touch()
            with self.assertRaises(ValueError):
                first_job_owned(file, os.getuid())
            self.assertEqual(first_job_owned(file, os.getuid(), allow_file=True), file)
            link = file.with_name("symlink")
            link.symlink_to(file)
            with self.assertRaises(ValueError):
                first_job_owned(link, os.getuid(), allow_file=True)

    def test_accepts_group_or_expanded_denial_without_dropins(self):
        self.assertTrue(serial_keyring_policy(self.policy))
        self.assertTrue(serial_keyring_policy(self.policy | {"SystemCallFilter": "~add_key keyctl request_key"}))
        for altered in ({"SystemCallFilter": "@keyring"}, {"SystemCallFilter": "~keyctl request_key"},
                        {"SystemCallErrorNumber": "EACCES"}, {"DropInPaths": "/tmp/override.conf"}):
            self.assertFalse(serial_keyring_policy(self.policy | altered))
