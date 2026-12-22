"""Exercise reference installation and teardown against disposable paths and OS stubs."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
# Rewrite only paths in a test copy. The shipped scripts keep their guest guard and
# fixed paths. Stub the operations that otherwise call systemd or change accounts.
GUEST_PATH = re.compile(r"(?<![\w/])/(?:etc/|run/|srv/|usr/(?:lib/|local/)|var/lib/)")
COMMON = r"""
WRIT_STATE_FILE=$FIXTURE_ROOT/state
WRIT_LIBEXEC=$FIXTURE_ROOT/usr/local/libexec/writ
WRIT_APPARMOR_PROFILE=$FIXTURE_ROOT/etc/apparmor.d/writ-bwrap
writ_parse_designated() { WRIT_DESIGNATED=test; WRIT_ARGS=("$@"); }
writ_guard() { :; }
state_setting() {
  awk -v key="$1" '$1 == "setting" && $2 == key { print $3 }' "$WRIT_STATE_FILE"
}
evidence_dir() { printf '%s\n' "$FIXTURE_ROOT"; }
writ_path_allowed() { [[ "$2" == "$FIXTURE_ROOT/"* ]]; }
id() { printf '1001\n'; }
getent() {
  if [ "$1" = group ] && [[ "$2" = writ || "$2" = writ-agents ]] && [ ! -e "$FIXTURE_ROOT/accounts" ]; then
    printf '%s:x:1002:\n' "$2"
  elif [ "$1" = passwd ] && [ "$2" = tester ]; then
    return 0
  else
    [ -e "$FIXTURE_ROOT/accounts/$1/$2" ]
  fi
}
install() { cp "${@: -2:1}" "${@: -1}"; }
chown() { :; }
runuser() {
  case "$3" in
    sh) return 0 ;;
    *) touch "$FIXTURE_ROOT/var/lib/writ/ledger/ledger.db"; return 87 ;;
  esac
}
systemctl() { printf '%s\n' "$*" >> "$FIXTURE_ROOT/systemctl.log"; }
userdel() { rm "$FIXTURE_ROOT/accounts/passwd/${@: -1}"; }
groupdel() {
  if [ -e "$FIXTURE_ROOT/accounts/passwd/$1" ]; then
    echo "cannot delete primary group $1" >&2
    return 88
  fi
  rm "$FIXTURE_ROOT/accounts/group/$1"
}
"""


class ReferenceServiceInstallTest(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)
        self.state = self.root / "state"
        self.setup_records = "setting agent_user writ-agent\nsetting job_user writ-job\n"
        self.state.write_text(self.setup_records)
        (self.root / "common.sh").write_text(COMMON)
        (self.root / "dummy").touch()
        (self.root / "etc").mkdir()
        (self.root / "etc/fstab").touch()

    def run_script(self, name, *args):
        script = self.root / name
        source = (HERE / name).read_text()
        script.write_text(GUEST_PATH.sub(lambda match: str(self.root) + match[0], source))
        return subprocess.run(
            ["bash", str(script), *args],
            env=dict(os.environ, FIXTURE_ROOT=str(self.root)),
            capture_output=True,
            text=True,
            timeout=10,
        )

    def install(self, *args):
        for path in (
            "usr/local/libexec/writ",
            "etc/writ",
            "etc/systemd/system",
            "var/lib/writ/keys",
            "var/lib/writ/ledger",
            "var/lib/writ/stores",
        ):
            (self.root / path).mkdir(parents=True, exist_ok=True)
        return self.run_script(
            "service-install.sh",
            "--serviced-binary",
            str(self.root / "dummy"),
            "--desktop-user",
            "tester",
            *args,
        )

    def test_port_above_unsigned_16_bit_range_refuses_before_journaling(self):
        result = self.install("--approval-port", "65536")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("invalid --approval-port", result.stderr)
        self.assertEqual(self.state.read_text(), self.setup_records)

    def test_dangling_key_destination_refuses_before_journaling(self):
        key = self.root / "var/lib/writ/keys/ingress_vm-1.json"
        key.parent.mkdir(parents=True)
        key.symlink_to(self.root / "missing")
        result = self.install()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"{key} already exists", result.stderr)
        self.assertEqual(self.state.read_text(), self.setup_records)

    def assert_partial_init_journal(self, args, approval):
        result = self.install(*args)
        self.assertEqual(result.returncode, 87, result.stderr)
        journal = self.state.read_text().splitlines()
        for path in ("var/lib/writ/ledger/ledger.db", "etc/writ/service.json",
                     "usr/local/libexec/writ/writ-serviced"):
            self.assertTrue((self.root / path).is_file())
            self.assertIn(f"file {self.root / path}", journal)
        units = ["unit writ-host.socket", "unit writ-admin.socket"]
        if approval:
            units.append("unit writ-approval.socket")
        self.assertEqual(journal[-len(units) - 1:], [*units, "unit writ.service"])
        approval_socket = self.root / "etc/systemd/system/writ-approval.socket"
        self.assertEqual(f"file {approval_socket}" in journal, approval)

    def test_failed_init_recovers_all_predeclared_paths(self):
        self.assert_partial_init_journal(["--approval-port", "65535"], approval=True)

    def test_install_without_approval_does_not_claim_its_socket(self):
        self.assert_partial_init_journal([], approval=False)

    def test_legacy_journal_removes_user_before_primary_group(self):
        self.state.write_text(
            "setting agent_user writ-agent\nsetting job_user writ-job\n"
            "user writ-job\ngroup writ-job\n"
        )
        for path in ("accounts/passwd/writ-job", "accounts/group/writ-job",
                     "accounts/passwd/writ-agent", "accounts/group/writ-agents"):
            entry = self.root / path
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.touch()
        result = self.run_script("teardown.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "accounts/passwd/writ-job").exists())
        self.assertFalse((self.root / "accounts/group/writ-job").exists())
        self.assertTrue((self.root / "accounts/passwd/writ-agent").exists())
        self.assertTrue((self.root / "accounts/group/writ-agents").exists())
        self.assertFalse(self.state.exists())

    def test_incomplete_teardown_keeps_journal(self):
        socket = self.root / "etc/systemd/system/writ-host.socket"
        socket.parent.mkdir(parents=True)
        socket.symlink_to(self.root / "missing")
        result = self.run_script("teardown.sh")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"LEFT {socket}", result.stdout)
        self.assertTrue(self.state.exists())

    def test_predeclared_unit_without_fragment_is_not_disabled(self):
        with self.state.open("a") as journal:
            journal.write("unit writ-host.socket\nunit writ.service\n")
        result = self.run_script("teardown.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = (self.root / "systemctl.log").read_text()
        self.assertNotIn("disable", commands)


if __name__ == "__main__":
    unittest.main()
