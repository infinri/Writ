"""Offline orchestration regression. No VM, SSH, host policy or trial is used."""
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

import orchestrate as o


def write(path, value):
    path.write_text(json.dumps(value))


class Series(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.series = self.root/"series"
        self.series.mkdir()
        self.profile = self.root/"profile"
        write(self.profile, {"reference_host_verified": True})
        self.plan = dict(role="calibration", blocks=[["idle", "idle"]]*120,
                         source="73c2842d9c10051d2c67ef29ef448258a5baafce",
                         profile=o.sha(self.profile))
        write(self.series/"plan.json", self.plan)
        self.overlay = self.root/"overlay"
        self.overlay.touch()
        def iso(t):
            return datetime.fromtimestamp(t, timezone.utc).isoformat()
        self.config = dict(series=str(self.series), overlay=str(self.overlay), plan=o.sha(self.series/"plan.json"),
                           receipts={"profile": str(self.profile)}, windows=[[iso(i), iso(i+1)] for i in range(120)])
        for key in ("base", "seed_image", "ssh_config", "ac_online", "boost", "temperature_millidegrees",
                    "guest_tool", "guest_source", "guest_kernel", "guest_adapter", "guest_broker", "guest_series"):
            self.config[key] = "/fixture/"+key
        self.config.update(vcpus=[1, 2], host_kernel="6.17.0-40-generic", implementation={
            name: o.sha(Path(o.__file__).with_name(name)) for name in
            ("orchestrate.py", "reference_host.py", "reference_guest.sh")})
        for key in ("machine_id_sha256", "overlay_sha256", "seed_sha256", "ssh_sha256"):
            self.config[key] = "a"*64
        self.file = self.root/"execution"
        write(self.file, self.config)
        self.digest = o.sha(self.file)
        self.clock = 0
        self.calls = []
        self.pausing = False
        self.addCleanup(patch.stopall)
        patch.object(o.host, "file_identities", return_value=()).start()
        self.preflight = patch.object(o.host, "check_inputs").start()
        self.backend = patch.object(o.host, "collect", side_effect=self.fake_guest).start()

    def fake_guest(self, c, plan, n, obs, end):
        self.calls.append(n)
        raw = self.series/f"{n:03}"
        raw.mkdir()
        hashes = []
        for i, name in enumerate(plan["blocks"][n-1]):
            step = raw/str(i)
            step.mkdir()
            write(step/"phase.json", {"name": name})
            hashes.append(o.sha(step/"phase.json"))
        write(raw/"block.json", dict(number=n, boot=str(n), plan=c["plan"], phases=hashes))
        (obs/"trace").write_bytes(b"synthetic")
        return str(n)

    def execute(self):
        def advance(s):
            self.clock += s
        c, plan, windows = o.inputs(self.file, self.digest)
        with redirect_stdout(io.StringIO()):
            o.run(c, plan, windows, self.digest, lambda: self.pausing, lambda: self.clock, advance)

    def test_full_calendar_and_read_only_completed_resume(self):
        self.execute()
        self.assertEqual(self.calls, list(range(1, 121)))
        done, state, following = o.state(self.series, self.digest)
        self.assertEqual((len(done), state, following), (120, "awaiting-independent-review", None))
        self.execute()
        self.assertEqual(self.preflight.call_count, 1)
        self.assertEqual(len(self.calls), 120)
        with o.tarfile.open(self.series/"120/telemetry.tar") as archive:
            self.assertEqual(archive.extractfile("host/trace").read(), b"synthetic")
        (self.series/"120/telemetry.tar").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "completion receipt"):
            self.execute()

    def test_pause_drains_then_resumes_next(self):
        def pause(*args):
            self.pausing = True
            return self.fake_guest(*args)
        self.backend.side_effect = pause
        self.execute()
        self.assertEqual(self.calls, [1])
        self.pausing = False
        self.execute()
        self.assertEqual(self.calls, [1, 2])

    def test_failed_machine_preflight_is_a_durable_attempt(self):
        self.preflight.side_effect = RuntimeError("wrong host")
        with self.assertRaisesRegex(RuntimeError, "wrong host"):
            self.execute()
        with self.assertRaisesRegex(ValueError, "claimed"):
            self.execute()
        self.backend.assert_not_called()
        self.preflight.assert_called_once()

    def test_failed_boot_never_retried(self):
        self.backend.side_effect = RuntimeError("collector died")
        with self.assertRaisesRegex(RuntimeError, "collector"):
            self.execute()
        self.assertTrue((o.journal_for(self.series)/"001/error.json").exists())
        with self.assertRaisesRegex(ValueError, "claimed"):
            self.execute()
        self.assertEqual(self.backend.call_count, 1)

    def test_crash_between_guest_and_host_receipts(self):
        def crash(*args):
            self.fake_guest(*args)
            raise KeyboardInterrupt
        self.backend.side_effect = crash
        with self.assertRaises(KeyboardInterrupt):
            self.execute()
        with self.assertRaisesRegex(ValueError, "claimed"):
            self.execute()
        self.assertEqual(self.calls, [1])

    def test_window_missed_consumes_slot(self):
        self.clock = 1
        with self.assertRaisesRegex(ValueError, "missed"):
            self.execute()
        self.clock = 0
        with self.assertRaisesRegex(ValueError, "claimed"):
            self.execute()
        self.backend.assert_not_called()

    def test_unregistered_inputs_overlap_and_partial_attempt(self):
        write(self.file, {})
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.execute()
        self.config["windows"][1] = self.config["windows"][0]
        write(self.file, self.config)
        with self.assertRaisesRegex(ValueError, "windows"):
            o.inputs(self.file, o.sha(self.file))
        (self.series/"001").mkdir()
        self.assertEqual(o.state(self.series, self.digest)[1:], ("claimed", 1))
        self.backend.assert_not_called()

    def test_lock_and_approval_boundaries(self):
        with o.writer(o.journal_for(self.series)), self.assertRaises(BlockingIOError):
            self.execute()
        self.plan["role"] = "candidate"
        write(self.series/"plan.json", self.plan)
        self.config["plan"] = o.sha(self.series/"plan.json")
        write(self.file, self.config)
        with self.assertRaises(KeyError):
            o.inputs(self.file, o.sha(self.file))
        self.backend.assert_not_called()


class Backend(unittest.TestCase):
    def test_guest_command_and_collector_failure(self):
        from types import SimpleNamespace
        import time
        for guest_status in (0, 3):
            with self.subTest(status=guest_status), tempfile.TemporaryDirectory() as tmp:
                series = Path(tmp)
                obs = series/"observations"
                obs.mkdir()
                guest = series/"guest-telemetry-001"
                guest.mkdir()
                (guest/"boot").write_text("synthetic-boot")
                c = dict(series=tmp, guest_series="/series", vcpus=[1, 2], overlay="/image", seed_image="/seed",
                         temperature_millidegrees="/sensor", ssh_config="/ssh", plan="plan",
                         guest_kernel="/kernel", guest_source="/source", guest_tool="/tool", guest_adapter="/adapter",
                         guest_broker="/broker", guest_slow_kernel="/slowed")
                launches = []
                @contextmanager
                def fake_process(argv, log, **kw):
                    launches.append(argv)
                    rc = guest_status if argv[0] == "ssh" else None
                    if argv[0] == "turbostat":
                        log.write_text("CPU Busy% Bzy_MHz\n1 5 2400\n")
                    yield SimpleNamespace(pid=100, poll=lambda: rc, returncode=rc)
                def output(argv, **kw):
                    if argv[0] == "turbostat":
                        return b"CPU Busy% Bzy_MHz\n1 5 2400\n"
                    return "100" if argv[0] == "ssh" else "synthetic topology"
                with patch.object(o.host, "process", fake_process), patch.object(o.host, "host_guard", return_value={}), patch.object(
                        o.host, "qmp_start", return_value=[101, 102]), patch.object(o.host, "cgroups", return_value={}), patch.object(
                        o.host.subprocess, "check_output", side_effect=output), patch.object(o.host.subprocess, "run",
                        return_value=SimpleNamespace(returncode=0)), patch.object(o.host.os, "sched_getaffinity",
                        side_effect=[{1}, {2}]), patch.object(o.host, "data", side_effect=lambda p:
                        Path(p).read_text() if str(p).startswith(tmp) else "40000"):
                    if guest_status:
                        with self.assertRaisesRegex(RuntimeError, "guest preflight"):
                            o.host.collect(c, {"role":"slowed"}, 1, obs, time.time()+60)
                    else:
                        self.assertEqual(o.host.collect(c, {"role":"slowed"}, 1, obs, time.time()+60), "synthetic-boot")
                self.assertEqual([argv[0] for argv in launches], ["qemu-system-x86_64", "turbostat", "ssh"])
                self.assertIn("snapshot=on", " ".join(launches[0]))
                self.assertIn("/slowed", launches[-1][-1])
                self.assertEqual(o.load(obs/"after.json")["guest_exit"], guest_status)


class QMP(unittest.TestCase):
    def test_only_own_vcpu_threads_pinned_before_resume(self):
        import os
        import time
        from types import SimpleNamespace
        commands = []
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as server:
            path = Path(tmp)/"test.sock"
            server.bind(str(path))
            server.listen(1)
            def serve():
                with server.accept()[0] as peer, peer.makefile("rwb") as io:
                    def reply(value):
                        io.write(json.dumps(value).encode()+b"\n")
                        io.flush()
                    reply({"QMP": {}})
                    for _ in range(3):
                        cmd = json.loads(io.readline())["execute"]
                        commands.append(cmd)
                        tids = [{"cpu-index": i, "thread-id": os.getpid()} for i in range(2)]
                        reply({"return": tids if cmd == "query-cpus-fast" else {}})
            worker = threading.Thread(target=serve)
            worker.start()
            with patch.object(os, "sched_setaffinity") as pin:
                o.host.qmp_start(path, SimpleNamespace(pid=os.getpid()), [4, 6], time.time()+5)
            worker.join()
        self.assertEqual(commands, ["qmp_capabilities", "query-cpus-fast", "cont"])
        self.assertEqual([args.args[1] for args in pin.call_args_list], [{4}, {6}])


if __name__ == "__main__":
    unittest.main()
