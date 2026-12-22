import copy
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest

from broker_fixture import (
    HELLO_DISK_PINS, JOB_LIMITS, PROVISION, REGISTRY, SCENARIO, SETTINGS, STATE, TEMPLATE,
    command_digest, digest, documents, environment_digest, launcher_hello, provision_key,
)
from broker_crash import CANARY, read_scenario
from deployment_report import check_broker_inputs
from gate_evidence import encode, parse


class BrokerFixtureTests(unittest.TestCase):
    def setUp(self):
        self.disk = {name: "sha256:" + f"{i:064x}" for i, name in enumerate(HELLO_DISK_PINS, 1)}
        self.config = {"maxima": dict(JOB_LIMITS),
                       "runtime_profiles": [{"id": "busybox", "digest": "sha256:" + "a" * 64}]}
        self.hello = {
            "contract": "writ-launch-hello/1", "build": "release", "instance": "live-instance",
            **self.disk, "runtime_profiles": self.config["runtime_profiles"],
            "bwrap_profile_digest": "sha256:" + "b" * 64,
            "maxima_digest": digest({"contract": "writ-launcher-maxima/1", "maxima": JOB_LIMITS}),
        }
        self.advisory = {
            "contract": "writ-service-config/1", "service": {"uid": 990, "gid": 990},
            "identities": {"agent_uids": [1001], "desktop_uids": [1000], "job_uid": 992},
            "ledger": "/var/lib/writ/ledger/ledger.db",
            "snapshots": "/var/lib/writ/stores/snapshots.db",
            "keys": {"dir": "/var/lib/writ/keys"},
            "sockets": {"activation": "systemd", "host": "/run/writ/host.sock",
                        "admin": "/run/writ/admin.sock", "host_gid": 991},
            "host_bindings": [{
                "uid": 1001, "tenant_id": "writ-ref", "project_id": "reference", "roles": ["agent"],
                "principal_id": "agent:writ-agent", "adapter_id": "writ-host-adapter:cli",
                "ingress_key_id": "ingress/vm-1",
            }],
            "containment": {
                "run_root": "/var/lib/writ/run",
                "jobs_cgroup_events": "/sys/fs/cgroup/writ.slice/writ-jobs.slice/cgroup.events",
                "sweep_wait_seconds": 10,
            },
        }

    def test_release_hello_matches_exact_artifacts_and_runtime(self):
        def verify(hello):
            return launcher_hello(encode(hello), self.config, self.disk)

        self.assertEqual(verify(self.hello), {**self.hello, "instance": ""})
        for variant in (
            {"build": "test-faults"}, {"instance": ""}, {"runtime_profiles": []},
            {"launcher_digest": "sha256:" + "9" * 64}, {"maxima_digest": "sha256:" + "9" * 64},
            {"bwrap_profile_digest": "unknown"},
        ):
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                verify({**self.hello, **variant})

    def test_production_scenario_is_closed_and_bound_to_its_two_inert_commands(self):
        pinned = launcher_hello(encode(self.hello), self.config, self.disk)
        files = documents(self.advisory, pinned, 1001, "2026-01-01T00:00:00Z")
        config, provision, scenario, settings = (files[p] for p in
                                                (TEMPLATE, PROVISION, SCENARIO, SETTINGS))
        check_broker_inputs(config, provision, read_scenario(encode(scenario)))
        self.assertEqual(config["host_bindings"], self.advisory["host_bindings"])
        self.assertEqual(config["sockets"], self.advisory["sockets"])
        self.assertEqual(config["ledger"], str(STATE / "ledger.db"))
        self.assertEqual(config["snapshots"], str(STATE / "snapshots.db"))
        self.assertGreater(config["limits"]["request_seconds"], JOB_LIMITS["wall_time_ms"] / 1000 + 5)
        self.assertEqual(settings["policy"]["known_capabilities"], ["runner.evaluate"])
        protection = settings["policy"]["workflow_protection"]
        self.assertEqual(protection["acceptance_policy_bundle_sha"],
                         provision["requirements"]["acceptance_policy_bundle_sha"])
        self.assertNotIn(provision["workflow"]["initial_state"], protection["protected_to_states"])
        self.assertEqual(protection["protected_transitions"], [])
        self.assertEqual(settings["pinned_hello"], pinned)
        for label, command, evaluator in zip(("original", "successor"),
                                              files[REGISTRY]["commands"], provision["evaluators"]):
            action = scenario[label]["action"]
            self.assertEqual(action["attributes"]["evaluator_id"], evaluator["evaluator_id"])
            self.assertEqual(evaluator["command"]["command_digest"], command_digest(command))
            self.assertEqual(evaluator["environment_digest"], environment_digest(pinned))
            self.assertIn(action["attributes"]["to_state"], protection["protected_to_states"])
            self.assertNotIn("program", action)
            self.assertEqual(action["requested_capabilities"], [])
            self.assertEqual(scenario[label]["expected_state_revision"], 0)
        original, successor = files[REGISTRY]["commands"]
        self.assertIn(CANARY.rstrip().decode("ascii"), original["program"])
        self.assertEqual(successor["program"], "#!/bin/sh\nexit 0\n")
        self.assertNotEqual(scenario["original"]["idempotency_key"], scenario["successor"]["idempotency_key"])

    def test_refuses_governed_or_wrong_peer_config(self):
        changed = copy.deepcopy(self.advisory)
        changed["host_bindings"][0]["uid"] += 1
        with self.assertRaises(ValueError):
            documents(changed, self.hello, 1001, "2026-01-01T00:00:00Z")
        with self.assertRaises(ValueError):
            documents({**self.advisory, "runner": "/etc/writ/runner-settings.json"}, self.hello,
                      1001, "2026-01-01T00:00:00Z")

    def test_key_publication_is_private_and_refuses_existing_file(self):
        owner = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "runner-attestation_qualification-1.json"
            provision_key(destination, owner, now)
            original = destination.read_bytes()
            key = parse(original)
            self.assertEqual(key["key_id"], "runner-attestation/qualification-1")
            self.assertEqual(len(bytes.fromhex(key["material"])), 32)
            info = destination.stat()
            self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink, info.st_uid, info.st_gid),
                             (0o600, 1, owner.pw_uid, owner.pw_gid))
            with self.assertRaises(FileExistsError):
                provision_key(destination, owner, now)
            self.assertEqual(destination.read_bytes(), original)
            self.assertEqual(list(destination.parent.iterdir()), [destination])
