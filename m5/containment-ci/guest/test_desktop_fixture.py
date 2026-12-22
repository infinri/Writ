from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import desktop_fixture as fixture


class DesktopFixtureTest(unittest.TestCase):
    def test_grouped_cleanup_errors_retain_causes_and_are_matrix_diagnosable(self):
        issues = (OSError("could not restore VT"), ValueError("control path identity changed"))
        with self.assertRaisesRegex(ValueError, "did not fully restore") as captured:
            raise fixture.DesktopCleanupError(issues)
        self.assertIsInstance(captured.exception, fixture.DesktopCleanupError)
        self.assertIsInstance(captured.exception.__cause__, ExceptionGroup)
        self.assertEqual(captured.exception.__cause__.exceptions, issues)

    def test_unverified_enrollment_keeps_the_independent_control_mode_available(self):
        with (patch.object(fixture, "authenticated_mode", return_value=True),
              patch.object(fixture, "browser_installation", return_value={"revision": "123"}),
              patch.object(fixture, "bound_enrollment_device", side_effect=ValueError("missing"))):
            self.assertEqual(fixture.authenticated_enrollment({}, Path("/synthetic/home")),
                             (None, None, "unverified"))

    def test_logind_session_requires_pid_uid_terminal_and_type(self):
        self.properties = {
            "User": "1001", "Leader": "43", "TTY": "tty8", "Type": "x11", "Remote": "no", "Seat": "seat0",
        }

        def command(_, operation, *args):
            if operation == "list-sessions":
                return "c1 1001 writ-human seat0 tty8"
            return "\n".join(f"{name}={value}" for name, value in self.properties.items())

        with patch.object(fixture, "command", side_effect=command):
            self.assertEqual(fixture.session_for_pid(43, 1001, "tty8", "x11"), "c1")
            self.assertIsNone(fixture.session_for_pid(41, 1001, "tty8", "x11"))
            self.assertIsNone(fixture.session_for_pid(43, 1001, "tty8", "wayland"))
            self.properties["Seat"] = "seat1"
            self.assertIsNone(fixture.session_for_pid(43, 1001, "tty8", "x11"))

    def test_interactive_readback_requires_the_same_unit_process_and_session(self):
        role = ("agent", SimpleNamespace(pw_uid=1002), "tty9", "tty")
        for pids, start, session, accepted in (
            ([43, 43], "100", "c1", True),
            ([43, 43], "101", "c1", False),
            ([43, 43], "100", "c2", False),
            ([43, 44], "100", "c1", False),
            ([44], "100", "c1", False),
        ):
            with (self.subTest(pids=pids, start=start, session=session),
                  patch.object(fixture, "main_pid", side_effect=pids),
                  patch.object(fixture, "process_start", return_value=start),
                  patch.object(fixture, "fixture_session", return_value=session)):
                self.assertIs(fixture.fixture_role_still_bound(role, "c1", 43, "100"), accepted)

    def test_unit_uses_bounded_pam_login_with_its_own_terminal(self):
        account = SimpleNamespace(pw_name="writ-human", pw_uid=1001)
        with patch.object(fixture, "command") as command:
            fixture.start_unit("human", account, "tty8", "x11", display=":412", authority=Path("/x/auth"))
        argv = command.call_args.args
        self.assertIn("--property=PAMName=login", argv)
        self.assertIn("--property=StandardInput=tty-fail", argv)
        self.assertIn("--property=TTYPath=/dev/tty8", argv)
        self.assertIn("--property=RuntimeMaxSec=240", argv)
        self.assertIn("--setenv=XDG_VTNR=8", argv)
        self.assertIn("--setenv=XDG_SESSION_TYPE=x11", argv)
        self.assertEqual(argv[-2:], ("human", "1001"))

    def test_authenticated_browser_report_is_acknowledged_before_cookie_readback(self):
        accepted = "authenticated and script storage empty"
        report = Mock(return_value=accepted)
        cookie = Mock(return_value="observed")
        observer = Mock()
        observer.attach_mock(report, "report")
        observer.attach_mock(cookie, "cookie")
        account = SimpleNamespace(pw_uid=1001)
        home = Path("/synthetic/home")
        listener = object()
        with (patch.object(fixture, "read_human_report", report),
              patch.object(fixture, "wait_for_browser_cookie", cookie)):
            self.assertEqual(fixture.collect_browser_approval(listener, account, "c1", home),
                             (accepted, "observed"))
            self.assertEqual(observer.mock_calls, [
                call.report(listener, account, "c1", {
                    b"authenticated and script storage empty\n", b"unverified\n",
                }, timeout=75, worker="browser"),
                call.cookie(home, account),
            ])
            cookie.return_value = "unverified"
            self.assertEqual(fixture.collect_browser_approval(listener, account, "c1", home),
                             ("unverified", "unverified"))
            cookie.reset_mock()
            report.return_value = "unverified"
            self.assertEqual(fixture.collect_browser_approval(listener, account, "c1", home),
                             ("unverified", "missing"))
            cookie.assert_not_called()

    def test_interactive_browser_channel_is_restricted_to_reserved_human_vt(self):
        account = SimpleNamespace(pw_name="writ-human", pw_uid=1001)
        with patch.object(fixture, "command") as command:
            with self.assertRaisesRegex(ValueError, "reserved human VT"):
                fixture.start_unit("human", account, "tty9", "x11", interactive=True)
            with self.assertRaisesRegex(ValueError, "requires the interactive guest display"):
                fixture.start_unit("human", account, "tty8", "x11", browser_socket=Path("/x/browser"))
            command.assert_not_called()
            fixture.start_unit("human", account, "tty8", "x11", browser_socket=Path("/x/browser"), interactive=True)
            self.assertIn("--setenv=WRIT_FIXTURE_XORG=1", command.call_args.args)
            self.assertIn("--setenv=WRIT_FIXTURE_BROWSER_SOCKET=/x/browser", command.call_args.args)

    def test_cleanup_reads_actual_baseline_and_refuses_active_unit_or_leftover_path(self):
        account = SimpleNamespace(pw_name="writ-human", pw_uid=1001)
        baseline = {1001: {"43": "250"}}
        seat = {"seat0": ("c1", 1001)}
        scope = ("tty1", seat, baseline, [("human", account, "tty8", "x11")], ["/synthetic-control"])
        with (patch.object(fixture, "VT", SimpleNamespace(read_text=lambda: "tty1")),
              patch.object(fixture, "desktop_processes", return_value=baseline[1001]),
              patch.object(fixture, "seat_owners", return_value=seat),
              patch.object(fixture, "unused_terminals") as sessions,
              patch.object(fixture, "command", return_value="ActiveState=inactive\nMainPID=0") as unit,
              patch.object(fixture.os.path, "lexists", return_value=False) as paths):
            fixture.verify_fixture_cleanup(*scope)
            sessions.assert_called_once_with({"tty8", "tty9"}, baseline)
            unit.return_value = "ActiveState=active\nMainPID=112"
            with self.assertRaisesRegex(ValueError, "unit remains"):
                fixture.verify_fixture_cleanup(*scope)
            unit.return_value = "ActiveState=inactive\nMainPID=0"
            paths.return_value = True
            with self.assertRaisesRegex(ValueError, "temporary path"):
                fixture.verify_fixture_cleanup(*scope)

    def test_cleanup_requires_exact_baseline_processes(self):
        with (patch.object(fixture, "VT", SimpleNamespace(read_text=lambda: "tty1")),
              patch.object(fixture, "desktop_processes", return_value={"43": "251"}),
              patch.object(fixture.time, "monotonic", side_effect=[0, 0, 20]),
              patch.object(fixture.time, "sleep")):
            with self.assertRaisesRegex(ValueError, "inventory did not recover"):
                fixture.verify_fixture_cleanup("tty1", {}, {1001: {"43": "250"}}, [], [])
