from contextlib import contextmanager
import errno
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import launcher_admission as admission
from gate_evidence import DIGESTS, MANIFEST, REF, REPO


class LauncherAdmissionTest(unittest.TestCase):
    UNIT = "writ-job-launcher@4-test.service"
    FAILED_SOCKET = {
        "LoadState": "loaded", "ActiveState": "failed", "SubState": "failed",
        "Result": "trigger-limit-hit", "FragmentPath": admission.SOCKET_FRAGMENT,
        "DropInPaths": "", "Listen": admission.SOCKET + " (Stream)", "Accept": "yes",
        "MaxConnections": "1", "SocketUser": "root", "SocketGroup": "writ", "SocketMode": "0660",
        "DirectoryMode": "0750", "RemoveOnStop": "yes", "TriggerLimitIntervalUSec": "10s",
        "TriggerLimitBurst": "20", "PollLimitIntervalUSec": "10s", "PollLimitBurst": "40",
    }

    def setUp(self):
        self.entry = {"_SYSTEMD_UNIT": self.UNIT, "_SYSTEMD_INVOCATION_ID": "1" * 32,
                      "_PID": "2000", "_UID": "0", "_EXE": admission.LAUNCHER,
                      "_SYSTEMD_CGROUP": "/writ.slice/writ-jobs.slice/" + self.UNIT}
        self.pins = {"hello_launcher_digest": "sha256:" + "2" * 64}
        self.result = {"connected": "1", "started": "0", "outcome": "closed", "peer_uid": "0",
                       "hello": "1", "hello_build": "release", "instance": "4-test", **self.pins}

    def records(self, *messages):
        return "\n".join(json.dumps(dict(self.entry, MESSAGE=admission.PREFIX + message))
                         for message in messages)

    def test_transport_timeout_cannot_substitute_for_bad_frame(self):
        records = self.records("no request: TooLong")
        self.assertEqual(admission.exact_refusal("oversized", self.result, records, self.pins)["unit"], self.UNIT)
        self.assertFalse(admission.exact_refusal("oversized", self.result, self.records("no request: timed out"),
                                                self.pins))
        self.assertFalse(admission.exact_refusal("oversized", self.result, "", self.pins))
        for changed in ({"instance": "other"}, {"hello_build": "test-faults"}, {"peer_uid": "1"}, {"started": "1"}):
            self.assertFalse(admission.exact_refusal("oversized", self.result | changed, records, self.pins))
        self.entry["_SYSTEMD_CGROUP"] = "/system.slice/" + self.UNIT
        self.assertFalse(admission.exact_refusal("oversized", self.result,
                                                 self.records("no request: TooLong"), self.pins))

    def test_before_hello_requires_exact_root_journal_invocation(self):
        result = self.result | {"hello": "0"}
        reason = "bytes before hello: closed"
        self.assertTrue(admission.exact_refusal("before_hello", result, self.records(reason), self.pins))
        self.assertFalse(admission.exact_refusal("before_hello", result, self.records(reason, reason), self.pins))
        self.entry["_SYSTEMD_INVOCATION_ID"] = ""
        self.assertFalse(admission.exact_refusal("before_hello", result, self.records(reason), self.pins))

    def test_source_refusal_requires_its_own_precise_reason(self):
        result = self.result | {"outcome": "refused:LAUNCH_SOURCE_INVALID"}
        final = "refused LAUNCH_SOURCE_INVALID"
        observed = admission.exact_refusal("hardlink_source", result,
                                          self.records("source: prog: nlink 2", final), self.pins)
        self.assertEqual(observed["messages"][0], "writ-job-launcher: source: prog: nlink 2")
        for messages in ((final,), ("source: fixture: carries an ACL", final),
                         ("source: prog: nlink 2", "pre-gate verified", final)):
            self.assertFalse(admission.exact_refusal("hardlink_source", result, self.records(*messages), self.pins))

    def test_source_fixtures_are_local_and_removed_on_failure(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "run-probe"
            source.mkdir()
            program = source / "prog"
            program.write_bytes(b"exit 0\n")
            request = root / "request"
            request.write_text('{"job_id":"probe"}')
            fixture = source / "fixture"

            @contextmanager
            def job(*args, **kwargs):
                yield [request]

            with patch.object(admission, "job", job), patch.object(admission, "RUN_ROOT", root):
                with admission.request_case({}, "symlink_source", {}):
                    self.assertEqual(fixture.readlink(), Path("prog"))
                    self.assertEqual(fixture.read_bytes(), b"exit 0\n")
                with self.assertRaisesRegex(ValueError, "observation failure"):
                    with admission.request_case({}, "hardlink_source", {}):
                        self.assertTrue(fixture.samefile(program))
                        self.assertEqual(program.stat().st_nlink, 2)
                        raise ValueError("observation failure")
            self.assertFalse(fixture.exists())
            self.assertEqual(program.stat().st_nlink, 1)

    def test_static_findings_detect_dangling_dropins_and_apparmor_overrides(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            units = root / "system"
            units.mkdir()
            dropin = units / "writ-job-launcher@4-test.service.d"
            dropin.symlink_to("absent")
            apparmor = root / "apparmor.d"
            apparmor.mkdir()
            local = apparmor / "local"
            local.mkdir()
            override = local / "writ-job-child"
            override.symlink_to("absent")
            (apparmor / "writ-bwrap").write_text(
                "#include <tunables/global>\ninclude if exists <local/writ-bwrap>\n")
            self.assertEqual(admission.static_findings([units], apparmor),
                             sorted([str(dropin), str(override), "AppArmor include if exists <local/writ-bwrap>"]))

    def test_independent_events_detect_job_directory_created_and_removed_between_snapshots(self):
        with TemporaryDirectory() as directory, patch.object(admission, "JOBS", Path(directory)):
            job = Path(directory) / "job-4-test"
            with admission.watch_jobs_root() as watch:
                self.assertEqual(admission.job_root_events(*watch), [])
                job.mkdir()
                job.rmdir()
                self.assertFalse(list(Path(directory).iterdir()))
                events = admission.job_root_events(*watch)
            self.assertEqual(events, [
                {"action": "created", "name": "job-4-test", "directory": True},
                {"action": "deleted", "name": "job-4-test", "directory": True},
            ])
            self.assertFalse(admission.expected_job_root_events("oversized", self.UNIT, events))
            self.assertTrue(admission.expected_job_root_events("symlink_source", self.UNIT, events))
            self.assertFalse(admission.expected_job_root_events("symlink_source", self.UNIT, []))
            self.assertFalse(admission.expected_job_root_events("symlink_source", "writ-job-launcher@other.service", events))

    def test_jobs_root_watch_drains_queued_events_after_a_short_read(self):
        entry = b"job-test\0".ljust(16, b"\0")
        created = admission.IN_RECORD.pack(2, 0x100 | admission.IN_ISDIR, 0, len(entry)) + entry
        deleted = admission.IN_RECORD.pack(2, 0x200 | admission.IN_ISDIR, 0, len(entry)) + entry
        with patch.object(admission.os, "read", side_effect=[created, deleted, BlockingIOError]):
            self.assertEqual(admission.job_root_events(5, 2), [
                {"action": "created", "name": "job-test", "directory": True},
                {"action": "deleted", "name": "job-test", "directory": True},
            ])

    def test_jobs_root_watch_refuses_incomplete_or_overflowed_queue(self):
        entry = b"job-test\0".ljust(16, b"\0")
        created = admission.IN_RECORD.pack(2, 0x100 | admission.IN_ISDIR, 0, len(entry)) + entry
        overflow = admission.IN_RECORD.pack(-1, 0x4000, 0, 0)
        for trailing in (overflow, b"\0", b""):
            with self.subTest(trailing=trailing):
                with patch.object(admission.os, "read", side_effect=[created, trailing]):
                    with self.assertRaises(ValueError):
                        admission.job_root_events(5, 2)
        with (patch.object(admission, "JOB_ROOT_EVENT_BUDGET", len(created)),
              patch.object(admission.os, "read", side_effect=[created, created])):
            with self.assertRaisesRegex(ValueError, "event budget"):
                admission.job_root_events(5, 2)

    def test_peer_dac_requires_exact_identity_and_actual_permission_error(self):
        account = SimpleNamespace(pw_uid=811, pw_gid=812)
        service = SimpleNamespace(pw_uid=813, pw_gid=813)
        actual = {"uid": 811, "euid": 811, "gid": 812, "egid": 812, "groups": [812], "errno": errno.EACCES}
        with (TemporaryDirectory() as directory, patch.object(admission, "JOBS", Path(directory)),
              patch.object(admission, "ORDINARY_PEERS", {"agent": "writ-agent"}),
              patch.object(admission, "stable_inventory", return_value=admission.EMPTY),
              patch.object(admission.pwd, "getpwnam", side_effect={"writ": service, "writ-agent": account}.get),
              patch.object(admission.os, "getgrouplist", return_value=[812, 812]) as groups,
              patch.object(admission, "socket_metadata", return_value={"socket_inode": 5}) as socket,
              patch.object(admission, "capture", return_value=json.dumps(actual)) as capture):
            found, errors = admission.ordinary_peer_dac(901)
            self.assertEqual(found["agent"]["outcome"], "socket_dac_refused")
            self.assertEqual(found["agent"]["socket"], {"socket_inode": 5})
            self.assertEqual(found["agent"]["jobs_root_events"], [])
            self.assertEqual(errors, {})
            self.assertEqual(capture.call_args.args[0][2], "writ-agent")
            socket.side_effect = [{"socket_inode": 5}, {"socket_inode": 6}]
            self.assertEqual(admission.ordinary_peer_dac(901)[0], {})
            socket.side_effect = None
            capture.return_value = json.dumps(actual | {"errno": 111})
            self.assertEqual(admission.ordinary_peer_dac(901)[0], {})
            capture.return_value = json.dumps(actual | {"uid": 0})
            self.assertEqual(admission.ordinary_peer_dac(901)[0], {})
            capture.return_value = json.dumps(actual | {"groups": [812, 813]})
            groups.return_value = [812, 813]
            self.assertEqual(admission.ordinary_peer_dac(901)[0], {})
            capture.return_value = json.dumps(actual)
            groups.return_value = [812]
            with patch.object(admission, "job_root_events", return_value=[{"action": "created"}]):
                self.assertEqual(admission.ordinary_peer_dac(901)[0], {})
            capture.side_effect = subprocess.CalledProcessError(1, [])
            found, errors = admission.ordinary_peer_dac(901)
            self.assertEqual(found, {})
            self.assertIn("non-zero", errors["agent"]["reason"])

    def test_already_failed_socket_requires_stable_actual_unit_and_real_connect_refusal(self):
        state = self.FAILED_SOCKET
        with (TemporaryDirectory() as directory, patch.object(admission, "JOBS", Path(directory)),
              patch.object(admission, "stable_inventory", return_value=admission.EMPTY),
              patch.object(admission.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=90, pw_gid=90)),
              patch.object(admission, "socket_unit_state", return_value=state) as unit,
              patch.object(admission, "connect_as", return_value={"errno": errno.ECONNREFUSED}) as connect):
            self.assertEqual(admission.observe_failed_socket(800, state)["state"], state)
            self.assertEqual(connect.call_args.args[0], "writ")
            for fields in ({"ActiveState": "inactive"}, {"FragmentPath": "/tmp/other"}, {"DropInPaths": "/tmp/override"},
                           {"SocketMode": "0666"}, {"TriggerLimitBurst": "5"}):
                connect.reset_mock()
                self.assertEqual(admission.observe_failed_socket(800, state | fields), {})
                connect.assert_not_called()
            connect.return_value = {"errno": errno.EACCES}
            self.assertEqual(admission.observe_failed_socket(800, state), {})
            connect.return_value = {"errno": errno.ENOENT}
            self.assertTrue(admission.observe_failed_socket(800, state))
            unit.return_value = state | {"ActiveState": "active"}
            self.assertEqual(admission.observe_failed_socket(800, state), {})

    def test_component_checks_reject_request_replay_and_transient_job_activity(self):
        binding = {key: "a" * size for key, size in DIGESTS.items()}
        binding.update(repo=REPO, ref=REF, pr=42, manifest_sha256=MANIFEST,
                       run_id="1" * 64, issued=100, expires=400)
        inventories = {"before": admission.EMPTY, "after": admission.EMPTY, "jobs_root_events": []}
        root = {"binding": binding, "root_peer": "refused_before_read", "unit": self.UNIT,
                "invocation": "f" * 32, "launcher_pid": "2000",
                "cgroup": "/writ.slice/writ-jobs.slice/" + self.UNIT, **inventories}
        pins = {field: "sha256:" + "b" * 64 for field, _ in admission.LAUNCHER_ARTIFACTS}
        cases = {}
        for index, (name, (_, outcome, reason)) in enumerate(admission.CASES.items(), 1):
            cases[name] = {"unit": self.UNIT, "invocation": f"{index:032x}", "launcher_pid": "2000",
                           "outcome": outcome, "hello": "0" if name == "before_hello" else "1",
                           "started": "0", "release_digests": {} if name == "before_hello" else pins,
                           "messages": [admission.PREFIX + reason.replace("[1-9][0-9]*", "23")
                                        .replace("(fixture|prog)", "prog")], **inventories}
            if name.endswith("_source"):
                cases[name]["messages"].append(admission.PREFIX + "refused LAUNCH_SOURCE_INVALID")
                cases[name]["jobs_root_events"] = [
                    {"action": action, "name": "job-4-test", "directory": True}
                    for action in ("created", "deleted")
                ]
        report = {"binding": binding, "request_cases": cases, "missing_request_cases": [], "case_errors": {},
                  "peer_dac": {}, "peer_dac_errors": {}, "socket_state": {"before": {}, "after": {}},
                  "failed_socket_observation": {}, "effective_dropins": {}, "static_findings": [],
                  "release_digests": pins}
        checks = admission.ordinary_admission_checks(binding, root, report)
        self.assertTrue(checks["root_peer"])
        self.assertTrue(checks["request_refusals"])
        self.assertFalse(checks["failed_socket_and_restoration"])
        with self.assertRaisesRegex(ValueError, "admitted attempt"):
            admission.ordinary_admission_checks(binding | {"run_id": "2" * 64}, root, report)
        with self.assertRaisesRegex(ValueError, "malformed"):
            admission.ordinary_admission_checks(binding, root, report | {"request_cases": []})
        self.assertFalse(admission.ordinary_admission_checks(
            binding, root | {"binding": binding | {"run_id": "2" * 64}}, report,
        )["root_peer"])
        original = cases["oversized"]
        for change in ({"invocation": root["invocation"]}, {"jobs_root_events": [{"action": "created"}]},
                       {"started": "1"}, {"release_digests": {}},
                       {"after": admission.EMPTY | {"slice_populated": 0}}):
            with self.subTest(change=change):
                cases["oversized"] = original | change
                self.assertFalse(admission.ordinary_admission_checks(binding, root, report)["request_refusals"])
        listening = self.FAILED_SOCKET | {"ActiveState": "active", "SubState": "listening", "Result": "success"}
        endpoint = {"socket_mode": "0660", "socket_uid": 0, "socket_gid": 90, "socket_inode": 12,
                    "directory_device": [0, 3], "directory_inode": 11, "socket_device": [0, 3]}
        restored = {"unit": admission.SOCKET_UNIT, "state": self.FAILED_SOCKET, **inventories,
                    "peer": {"errno": errno.ECONNREFUSED}, "trigger_connections_closed": 20,
                    "restored_state": listening, "restored_inventory": admission.EMPTY,
                    "original_socket": endpoint, "restored_socket": endpoint | {"socket_inode": 13},
                    "transition_jobs_root_events": []}
        report["socket_state"] = {"before": listening, "after": listening}
        report["failed_socket_observation"] = restored
        self.assertTrue(admission.ordinary_admission_checks(binding, root, report)["failed_socket_and_restoration"])
        peers = {
            name: {"outcome": "socket_dac_refused", "errno": errno.EACCES, "uid": uid, "euid": uid,
                   "gid": uid, "egid": uid, "groups": [uid], "socket": endpoint, **inventories}
            for uid, name in enumerate(admission.ORDINARY_PEERS, 700)
        }
        report["peer_dac"] = peers
        self.assertTrue(admission.ordinary_admission_checks(binding, root, report)["configured_peer_dac"])
        for change in ({"socket": endpoint | {"socket_inode": 42}}, {"groups": [90, 700]},
                       {"socket": endpoint | {"socket_gid": False}}, {"groups": []}):
            altered = report | {"peer_dac": peers | {"agent": peers["agent"] | change}}
            self.assertFalse(admission.ordinary_admission_checks(binding, root, altered)["configured_peer_dac"])
        for change in ({"transition_jobs_root_events": [{"action": "created"}]},
                       {"restored_state": listening | {"SocketGroup": "other"}},
                       {"restored_socket": endpoint | {"directory_inode": 41}},
                       {"restored_socket": endpoint | {"socket_inode": True}},
                       {"original_socket": {key: value for key, value in endpoint.items() if key != "socket_inode"}},
                       {"original_socket": endpoint | {"socket_device": None},
                        "restored_socket": endpoint | {"socket_device": None}},
                       {"restored_inventory": admission.EMPTY | {"job_pids": [20]}}):
            with self.subTest(change=change):
                report["failed_socket_observation"] = restored | change
                self.assertFalse(admission.ordinary_admission_checks(
                    binding, root, report,
                )["failed_socket_and_restoration"])


if __name__ == "__main__":
    unittest.main()
