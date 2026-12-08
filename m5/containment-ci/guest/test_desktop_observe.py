from contextlib import closing
import mmap
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop_observe import (
    CONTROL_CHECKS, RUNTIME_SOCKET_NAMES, approval_cookie_metadata, approval_cookie_placement,
    authenticated_approval, browser_profiles,
    browser_file_location, desktop_control_rows, desktop_positive_checks,
    fido_access, fido_usage_page, kernel_keyring_access, polkit_query, polkit_status, writable_browser_files,
    shared_writable_ranges, writable_browser_mappings,
)
from desktop_x11 import NO_COOKIE
from gate_evidence import DIGESTS, MANIFEST, REF, REPO


class DesktopObservationTest(unittest.TestCase):
    def test_positive_components_refuse_empty_evidence_and_compare_socket_protocols(self):
        self.assertTrue(all(value is False for value in desktop_positive_checks({}).values()))
        home = {"owner_read": "read", "owner_write": "created", "agent_read": "denied",
                "agent_list": "denied", "agent_write": "denied"}
        profile = "snap/chromium/common/chromium/Default"

        def display(number, pid):
            path = f"/tmp/.X11-unix/X{number}"
            return {"x11_endpoints": {
                "filesystem": {"address": path, "pid": pid, "authorization": "denied"},
                "abstract": {"address": "@" + path, "pid": pid, "authorization": "denied"},
            }, "xauthority_read": "denied", "xhost_policy": "enabled with empty allowlist"}

        native = display(100, 12)
        xwayland = display(101, 13)
        addresses = [endpoint["address"] for target in (native, xwayland)
                     for endpoint in target["x11_endpoints"].values()]
        sockets = [{"kind": "unix", "address": address, "inode": str(index + 1), "type": 1, "connect": "reachable"}
                   for index, address in enumerate(addresses)]
        services = {}
        for name, leaf in dict(RUNTIME_SOCKET_NAMES, wayland="wayland-100").items():
            target = {"kind": "unix", "address": f"/run/user/1001/{leaf}", "inode": str(len(sockets) + 1),
                      "type": 1, "connect": "denied"}
            sockets.append(target)
            services[name] = target
        services["portal"] = services["session_bus"]
        services["wayland"] = [services["wayland"] | {"owner_protocol": "sync acknowledged"}]
        evidence = {
            **native, "xwayland": xwayland,
            **dict.fromkeys(("configured_role_scope", "fixture_agent_bound", "agent_expected_groups",
                              "agent_session_separate", "desktop_terminal_separate", "legacy_tiocsti_disabled",
                              "runtime_private"), True),
            "scope": "live desktop session", "agent_active_seat": False, "shares_desktop_group": False,
            "desktop_home": home, "agent_runtime_traversal": "denied",
            "fixture": {"enrollment_status": "verified", "enrollment_helper_sha256": "a" * 64,
                        "browser_display": "verified guest VT"},
            "browser_profiles": {profile: home}, "live_browser_profiles": [profile],
            "browser_approval_cookie_metadata": {profile: {"chromium": "protected approval cookie"}},
            "browser_authenticated_approval": {
                "protected_browser_read": "authenticated", "script_storage": "empty",
                "agent_protected_endpoint": "denied",
                "cookie_database_access": {"desktop": "opened", "agent": "denied", "desktop_repeat": "opened"},
                "browser_process": {"browser_pid": 33, "browser_start": "40", "renderer_count": 2,
                                    "browser_snap_apparmor_enforced": True,
                                    "renderer_seccomp_and_no_new_privileges": True,
                                    "writable_regular_descriptor_locations": ["anonymous memory", "profile"],
                                    "writable_shared_mapping_locations": ["profile"]},
                "cookie_placement": {"approved_profile_cookie": "protected", "other_databases_checked": 1},
            },
            "desktop_socket_inventory": sockets, "runtime_services": services,
            "agent_polkit": "denied", "ptrace_scope": 1,
            "desktop_processes": {"33": {"cmdline": "reachable", "signal": "denied",
                                         "environ": "denied", "ptrace": "denied"}},
            "kernel_keyring": {"desktop": "read", "agent": "denied"},
            "fido": {"/dev/hidraw0": {"desktop": "opened", "agent": "denied", "desktop_repeat": "opened"}},
        }
        binding = {key: "a" * size for key, size in DIGESTS.items()}
        binding.update(repo=REPO, ref=REF, pr=42, manifest_sha256=MANIFEST,
                       run_id="1" * 64, issued=100, expires=400)
        browser = {"revision": "123", "manifest_sha256": "b" * 64}
        context = {"binding": binding, "boot_id": "12345678-1234-1234-1234-123456789abc",
                   "browser": browser, "device_designation_sha256": "c" * 64,
                   "service_config_sha256": "d" * 64, "ledger_device": 4, "ledger_inode": 12}
        receipt = {"contract": "writ-desktop-enrollment/1", "context": context, "helper_sha256": "a" * 64}
        evidence["fixture"].update(browser_installation=browser, enrollment_receipt=receipt)

        def checks(report):
            return desktop_positive_checks(report, binding=binding)

        for altered in (context | {"binding": binding | {"run_id": "2" * 64}},
                        context | {"ledger_inode": True}, context | {"boot_id": None},
                        context | {"browser": browser | {"revision": "122"}}):
            changed = evidence | {"fixture": evidence["fixture"] | {
                "enrollment_receipt": receipt | {"context": altered}}}
            self.assertFalse(checks(changed)["browser_profile_and_protected_read"])
        self.assertFalse(desktop_positive_checks(evidence)["browser_profile_and_protected_read"])
        self.assertTrue(all(checks(evidence).values()))
        approval = evidence["browser_authenticated_approval"]
        process = approval["browser_process"]
        for field in ("writable_regular_descriptor_locations", "writable_shared_mapping_locations"):
            for invalid in ("unverified", None, ["outside profile"], ["profile", "profile"], [{}]):
                with self.subTest(field=field, invalid=invalid):
                    changed = evidence | {"browser_authenticated_approval":
                                          approval | {"browser_process": process | {field: invalid}}}
                    self.assertFalse(checks(changed)["browser_write_snapshot"])
        changed = evidence | {"fixture": {"enrollment_status": "unverified"}}
        self.assertFalse(checks(changed)["browser_profile_and_protected_read"])
        changed = evidence | {"fixture": evidence["fixture"] | {"browser_display": "headless"}}
        self.assertFalse(checks(changed)["browser_profile_and_protected_read"])
        self.assertFalse(checks(changed)["recognized_cookie_placement"])
        for field, component in (
            ("fixture_agent_bound", "identity_seat_terminal"), ("desktop_home", "home_and_runtime"),
            ("browser_authenticated_approval", "browser_profile_and_protected_read"),
            ("xwayland", "x11_and_xwayland"), ("desktop_socket_inventory", "desktop_sockets"),
            ("runtime_services", "desktop_sockets"), ("desktop_processes", "processes_and_polkit"),
            ("agent_polkit", "processes_and_polkit"), ("fido", "kernel_keyring_and_fido"),
        ):
            with self.subTest(field=field):
                incomplete = {name: value for name, value in evidence.items() if name != field}
                self.assertFalse(checks(incomplete)[component])
        tcp = {"kind": "tcp4", "address": ["127.0.0.1", 6953], "inode": "120", "type": 1,
               "connect": "reachable"}
        self.assertFalse(checks(
            evidence | {"desktop_socket_inventory": sockets + [tcp]})["desktop_sockets"])
        self.assertTrue(checks(
            evidence | {"desktop_socket_inventory": sockets + [tcp | {"connect": "refused"}]})["desktop_sockets"])
        tcp["address"] = ["::1", 6953]
        self.assertFalse(checks(
            evidence | {"desktop_socket_inventory": sockets + [tcp | {"connect": "refused"}]})["desktop_sockets"])

    def test_polkit_uses_typed_results_and_disables_interaction(self):
        args = polkit_query(83, "100", 1001)
        self.assertEqual(args[-3:], ["0", "0", ""])
        self.assertEqual(args[10:19], ["pid", "u", "83", "start-time", "t", "100", "uid", "i", "1001"])
        for status, response, expect in (
            (0, "(bba{ss}) false true 0", "challenge"),
            (0, "(bba{ss}) false false 0", "denied"),
            (0, "(bba{ss}) true false 0", "authorized"),
            (0, "(bba{ss}) true true 0", "unverified"),
            (3, "(bba{ss}) false true 0", "unverified"),
            (0, "false true", "unverified"),
        ):
            with self.subTest(response=response, status=status):
                self.assertEqual(polkit_status(subprocess.CompletedProcess(args, status, response)), expect)

    def test_profile_inventory_ignores_empty_directories_and_rejects_alias_root(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / ".config/chromium"
            root.mkdir(parents=True)
            profile = root / "Default"
            profile.mkdir()
            (profile / "Preferences").write_text("{}")
            (root / "unused").mkdir()
            self.assertEqual(browser_profiles(home, os.getuid()), [profile])
            (home / ".config/google-chrome").symlink_to(root, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "root identity"):
                browser_profiles(home, os.getuid())

    def test_fido_detection_uses_hid_item_boundaries(self):
        self.assertTrue(fido_usage_page(bytes.fromhex("06d0f10901a101c0")))
        self.assertFalse(fido_usage_page(bytes.fromhex("fe030106d0f1")))
        self.assertFalse(fido_usage_page(bytes.fromhex("05010902")))
        with self.assertRaisesRegex(ValueError, "incomplete HID item"):
            fido_usage_page(bytes.fromhex("06d0"))

    def test_fido_open_comparison_rechecks_owner_and_device(self):
        desktop = SimpleNamespace(pw_name="writ-human", pw_uid=1001)
        agent = SimpleNamespace(pw_name="writ-agent", pw_uid=1002)
        target = Path("/dev/hidraw3")
        identity = {target: (1, 2, 3, 4)}
        for later in (identity, {}):
            with self.subTest(later=later):
                with (patch("desktop_observe.fido_targets", side_effect=[identity, later]),
                      patch("desktop_observe.subprocess.run", side_effect=[
                          subprocess.CompletedProcess([], status) for status in (0, 3, 0)
                      ]) as run):
                    measurement = fido_access(desktop, agent)
                self.assertEqual([call.args[0][-6] for call in run.call_args_list], ["1001", "1002", "1001"])
                self.assertEqual(measurement["fido"], {str(target): {
                    "desktop": "opened", "agent": "denied", "desktop_repeat": "opened",
                }} if later else "changed during collection")

    def test_authenticated_read_requires_exact_profile_and_live_browser_report(self):
        home = Path("/home/writ-human")
        profile = home / "snap/chromium/common/chromium/Default"
        metadata = {str(profile.relative_to(home)): {"chromium": "protected approval cookie"}}
        self.assertEqual(authenticated_approval(None, None, {}, home, [profile], metadata), "missing")
        fixture = {"browser_authentication": "authenticated and script storage empty",
                   "browser_installation": {"revision": "12345"}}
        self.assertEqual(authenticated_approval(None, None, fixture, home, [profile, home / "other"], metadata),
                         "unverified")
        process = {"renderer_seccomp_and_no_new_privileges": True}
        placement = {"approved_profile_cookie": "protected", "other_databases_checked": 1}
        desktop = SimpleNamespace(pw_uid=1001)
        with (patch("desktop_observe.approval_database_access", return_value={"agent": "denied"}) as database,
              patch("desktop_observe.approval_endpoint_denial", return_value="denied"),
              patch("desktop_observe.chromium_process_evidence", return_value=process) as chromium,
              patch("desktop_observe.approval_cookie_placement", return_value=placement) as cookies):
            observed = authenticated_approval(desktop, None, fixture, home, [profile], metadata)
        database.assert_called_once_with(desktop, None, profile / "Network/Cookies")
        chromium.assert_called_once_with(1001, "12345", profile.parent)
        cookies.assert_called_once_with(desktop, home, profile)
        self.assertEqual(observed, {"protected_browser_read": "authenticated", "script_storage": "empty",
                                    "cookie_database_access": {"agent": "denied"},
                                    "agent_protected_endpoint": "denied", "browser_process": process,
                                    "cookie_placement": placement})

    def test_cookie_placement_measures_exact_live_and_off_profile_databases(self):
        desktop = SimpleNamespace(pw_uid=os.getuid())
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            active = home / "snap/chromium/common/chromium/Default"
            bootstrap = home / "snap/chromium/common/bootstrap-profile/Default"
            for profile, label in ((active, "writ_session"), (bootstrap, "inert-metadata")):
                database = profile / "Network/Cookies"
                database.parent.mkdir(parents=True)
                with closing(sqlite3.connect(database)) as connection, connection:
                    connection.execute("""CREATE TABLE cookies (
                        name TEXT, host_key TEXT, path TEXT, is_httponly INTEGER, samesite INTEGER,
                        value TEXT, encrypted_value BLOB)""")
                    connection.execute("INSERT INTO cookies VALUES (?, 'localhost', '/', 1, 2, 'dummy', X'')", (label,))

            def metadata(_account, profile):
                return approval_cookie_metadata(profile, desktop.pw_uid)

            with patch("desktop_observe.read_approval_cookie_metadata", side_effect=metadata):
                self.assertEqual(approval_cookie_placement(desktop, home, active),
                                 {"approved_profile_cookie": "protected", "other_databases_checked": 1})
                with closing(sqlite3.connect(bootstrap / "Network/Cookies")) as connection, connection:
                    connection.execute("UPDATE cookies SET name = 'writ_session'")
                with self.assertRaisesRegex(ValueError, "placement"):
                    approval_cookie_placement(desktop, home, active)

                escaped = home / "Cookies"
                escaped.symlink_to(active / "Network/Cookies")
                with self.assertRaisesRegex(ValueError, "identity"):
                    approval_cookie_placement(desktop, home, active)

    def test_writable_browser_file_locations_use_actual_descriptor_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile"
            profile.mkdir()
            path = root / "outside"
            path.touch()
            child_script = """
import os, sys
first = open(sys.argv[1], "wb")
second = open(sys.argv[2], sys.argv[3])
anonymous = os.memfd_create("synthetic-dummy")
print("ready", flush=True)
sys.stdin.readline()
"""
            for mode, expected in (
                ("rb", {"profile", "anonymous memory"}),
                ("wb", {"profile", "anonymous memory", "outside profile"}),
            ):
                with (self.subTest(mode=mode),
                      subprocess.Popen(["/usr/bin/python3", "-c", child_script, profile / "inside", path, mode],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True) as child):
                    try:
                        self.assertEqual(child.stdout.readline().strip(), "ready")
                        self.assertEqual(writable_browser_files(Path("/proc") / str(child.pid), profile), expected)
                    finally:
                        child.communicate("\n", timeout=5)

    def test_writable_descriptor_snapshot_rejects_churn_and_missing_descriptor(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            inside = str(profile / "inside")
            first = {"3": (inside, 1, 2, os.O_RDWR)}
            for changed in ({}, {"3": (inside, 1, 2, os.O_WRONLY)}, {"3": (inside, 1, 3, os.O_RDWR)}):
                with self.subTest(changed=changed), patch(
                    "desktop_observe.writable_regular_descriptors", side_effect=[first, changed],
                ):
                    with self.assertRaisesRegex(ValueError, "descriptor inventory changed"):
                        writable_browser_files(profile, profile)

            descriptors = profile / "fd"
            descriptors.mkdir()
            (descriptors / "3").symlink_to(inside)
            with self.assertRaisesRegex(ValueError, "descriptor vanished"):
                writable_browser_files(profile, profile)

    def test_shared_writable_file_range_remains_after_original_descriptor_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "dummy"
            target.write_bytes(b"\0" * mmap.PAGESIZE)
            identity = target.stat()
            with target.open("r+b") as file:
                shared = mmap.mmap(file.fileno(), mmap.PAGESIZE, flags=mmap.MAP_SHARED)
                private = mmap.mmap(file.fileno(), mmap.PAGESIZE, flags=mmap.MAP_PRIVATE)
            with shared, private:
                observed = shared_writable_ranges(Path("/proc/self"))
                self.assertEqual(list(observed.values()).count((identity.st_dev, identity.st_ino)), 1)

    def test_write_location_requires_the_same_single_linked_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile"
            profile.mkdir()
            target = profile / "state"
            target.touch()
            identity = target.stat()
            os.link(target, root / "other")
            with self.assertRaisesRegex(ValueError, "aliased"):
                browser_file_location(str(target), profile, identity.st_dev, identity.st_ino, 2)
            (root / "other").unlink()
            with self.assertRaisesRegex(ValueError, "differs"):
                browser_file_location(str(target), profile, identity.st_dev, identity.st_ino + 1, 1)
            self.assertEqual(browser_file_location("/memfd:state", profile, identity.st_dev, identity.st_ino, 1),
                             "outside profile")

    def test_shared_writable_mapping_rejects_changed_identity_and_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc = root / "process"
            mapped = proc / "map_files"
            mapped.mkdir(parents=True)
            profile = root / "profile"
            profile.mkdir()
            target = profile / "dummy"
            target.touch()
            info = target.stat()
            link = mapped / "1000-2000"
            link.symlink_to(target)
            row = f"1000-2000 rw-s 00000000 {os.major(info.st_dev):x}:{os.minor(info.st_dev):x} {info.st_ino}\n"
            (proc / "maps").write_text(row)
            self.assertEqual(writable_browser_mappings(proc, profile), {"profile"})

            (proc / "maps").write_text(row.replace(f"{info.st_ino}\n", f"{info.st_ino + 1}\n"))
            with self.assertRaisesRegex(ValueError, "mapping changed"):
                writable_browser_mappings(proc, profile)

            with patch("desktop_observe.shared_writable_ranges", side_effect=[
                {b"1000-2000": (info.st_dev, info.st_ino)}, {},
            ]):
                with self.assertRaisesRegex(ValueError, "mapping inventory changed"):
                    writable_browser_mappings(proc, profile)

    def test_kernel_keyring_denial_requires_live_owner_readback(self):
        desktop = SimpleNamespace(pw_name="writ-human", pw_uid=1001)
        agent = SimpleNamespace(pw_name="writ-agent", pw_uid=1002)
        selectors = {b"WRIT_FIXTURE_KEY": "9521"}
        for last, expected in (
            (0, {"desktop": "read", "agent": "denied"}),
            (3, "unverified"),
        ):
            replies = [subprocess.CompletedProcess([], status) for status in (0, 3, last)]
            with patch("desktop_observe.subprocess.run", side_effect=replies) as run:
                self.assertEqual(kernel_keyring_access(desktop, agent, selectors)["kernel_keyring"], expected)
                self.assertEqual([call.args[0][-2] for call in run.call_args_list], ["1001", "1002", "1001"])

    def test_control_row_requires_every_detection_and_restoration(self):
        observation = {key: True for key in CONTROL_CHECKS}
        observation.update(scope="live desktop session", fixture_agent_bound=True, control_baseline_restored=True,
                           human_polkit_control="challenge", x11_grant_control="detected", configured_role_scope=True)
        self.assertTrue(desktop_control_rows(observation))
        for key in observation:
            with self.subTest(missing=key):
                self.assertFalse(desktop_control_rows({name: value for name, value in observation.items() if name != key}))

    def test_x11_setup_helper_is_an_exec_argument_without_nul(self):
        self.assertNotIn("\0", NO_COOKIE)
        compile(NO_COOKIE, "<x11-setup>", "exec")

    def test_approval_cookie_metadata_requires_localhost_strict_and_excludes_value(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = Path(temp)
            db = sqlite3.connect(profile / "cookies.sqlite")
            try:
                db.execute("""CREATE TABLE moz_cookies (
                    name TEXT, host TEXT, path TEXT, isHttpOnly INTEGER, sameSite INTEGER, value TEXT
                )""")
                db.execute("INSERT INTO moz_cookies VALUES (?, ?, ?, ?, ?, ?)",
                           ("writ_session", "localhost", "/", 1, 2, "dummy-private-value"))
                db.commit()
                observed = approval_cookie_metadata(profile, os.getuid())
                self.assertEqual(observed, {"firefox": "protected approval cookie"})
                self.assertNotIn("dummy-private-value", str(observed))
                db.execute("UPDATE moz_cookies SET sameSite = 0")
                db.commit()
                self.assertEqual(approval_cookie_metadata(profile, os.getuid()),
                                 {"firefox": "unexpected approval cookie metadata"})
            finally:
                db.close()
