import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import peer_control
from peer_control import SERVICED, advisory_config, parse_map, translated, validate_refusal, verify_maps


class PeerControlTests(unittest.TestCase):
    def setUp(self):
        self.service = SimpleNamespace(pw_uid=990, pw_gid=990)
        self.agent = SimpleNamespace(pw_uid=1001, pw_gid=1002)
        self.map = parse_map("0 0 1\n990 990 1\n")
        self.unit = "writ-peer-example.service"
        self.invocation = "a" * 32
        self.entry = {
            "MESSAGE": "writ-serviced: Host refused uid 65534 pid 456: Overflow",
            "_SYSTEMD_UNIT": self.unit, "_SYSTEMD_INVOCATION_ID": self.invocation,
            "_PID": "123", "_UID": "990", "_EXE": SERVICED,
        }

    def test_exclusion_uses_receiver_mapping_and_preserves_service_identity(self):
        verify_maps("user:[1]", "user:[2]", self.map, self.map, self.service, self.agent)
        self.assertEqual(translated(self.map, self.service.pw_uid), self.service.pw_uid)
        self.assertIsNone(translated(self.map, self.agent.pw_uid))
        for host_ns, receiver_ns, ranges in (
            ("user:[1]", "user:[1]", self.map),
            ("user:[1]", "user:[2]", parse_map("0 0 1\n990 990 12\n")),
            ("user:[1]", "user:[2]", parse_map("0 0 1\n991 990 1\n")),
        ):
            with self.subTest(ranges=ranges), self.assertRaises(ValueError):
                verify_maps(host_ns, receiver_ns, ranges, self.map, self.service, self.agent)

    def test_refuses_empty_malformed_or_overlapping_maps(self):
        for invalid in ("", "-1 0 1", "0 0", "1 4 0", "0 0 5\n6 4 1", "4294967294 0 3"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_map(invalid)

    def test_refusal_is_exact_pid_invocation_endpoint_and_overflow_status(self):
        def verify(rows):
            return validate_refusal(rows, self.unit, self.invocation, 123, 990, 456)

        self.assertEqual(verify([self.entry]), self.entry["MESSAGE"])
        for changes in (
            {"MESSAGE": "writ-serviced: Host refused uid 65534 pid 457: Overflow"},
            {"MESSAGE": "writ-serviced: Admin refused uid 65534 pid 456: Overflow"},
            {"MESSAGE": "writ-serviced: Host refused uid 1001 pid 456: Unlisted"},
            {"_SYSTEMD_INVOCATION_ID": "b" * 32}, {"_SYSTEMD_UNIT": "writ.service"},
            {"_PID": "124"}, {"_UID": "0"}, {"_EXE": "/usr/bin/python3"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                verify([self.entry | changes])
        with self.assertRaises(ValueError):
            verify([self.entry, self.entry])

    def test_fixture_copies_only_identities_and_exact_host_binding(self):
        fixture_root = Path("/run/writ-peer-synthetic")
        ordinary = {
            "service": {"uid": 990, "gid": 990}, "identities": {"agent_uids": [1001]},
            "host_bindings": [{"uid": 1001, "project_id": "reference"}],
            "keys": {"dir": "/production/keys"}, "ledger": "/production/ledger.db",
            "snapshots": "/production/snapshots.db", "approval": {"port": 38173},
            "containment": {"run_root": "/production/run"},
        }
        config = advisory_config(fixture_root / "state", fixture_root / "sockets",
                                 ordinary, self.service, self.agent)
        self.assertEqual(config["host_bindings"], ordinary["host_bindings"])
        self.assertEqual(config["keys"]["dir"], str(fixture_root / "state/keys"))
        self.assertEqual(config["ledger"], str(fixture_root / "state/ledger.db"))
        self.assertFalse({"approval", "containment", "runner", "deployment"} & config.keys())
        with self.assertRaises(ValueError):
            advisory_config(fixture_root, fixture_root, ordinary | {"runner": "/production/runner"},
                            self.service, self.agent)

    def test_stable_numeric_pid_cannot_hide_production_daemon_exit(self):
        descriptor, other_end = os.pipe()
        self.addCleanup(os.close, other_end)

        def observe(_binding, pid):
            self.assertEqual(pid, 123)
            os.fstat(descriptor)
            return {"synthetic_fixture_finished": True}

        with (patch.object(peer_control, "check_binding"),
              patch.object(peer_control, "confirm_guest"),
              patch.object(peer_control.Path, "read_text", return_value="65534\n"),
              patch.object(peer_control, "service_pid", return_value=123),
              patch.object(peer_control.os, "pidfd_open", return_value=descriptor) as open_pid,
              patch.object(peer_control, "process_exited", side_effect=[False, True]) as exited,
              patch.object(peer_control, "observe_fixture", side_effect=observe) as fixture):
            with self.assertRaisesRegex(ValueError, "changed during observation"):
                peer_control.observe_peer_overflow({})
        open_pid.assert_called_once_with(123)
        fixture.assert_called_once_with({}, 123)
        self.assertEqual([call.args for call in exited.call_args_list], [(descriptor,), (descriptor,)])
        with self.assertRaises(OSError):
            os.fstat(descriptor)
