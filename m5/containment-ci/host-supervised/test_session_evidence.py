from copy import deepcopy
import hashlib
import unittest

from admission_evidence import LAUNCHER_ARTIFACTS, admission_verified
from desktop_evidence import desktop_lifetime_verified
from gate_evidence import DIGESTS, MANIFEST, REF, REPO, encode
from session_evidence_fixtures import admission_session, desktop_session


class SessionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.binding = {k: "a" * n for k, n in DIGESTS.items()} | dict(
            repo=REPO, ref=REF, manifest_sha256=MANIFEST, pr=4, issued=100, expires=400, run_id="2" * 64)

    def test_overflow_requires_unmapped_identity_same_socket_window_and_lossless_no_job_trace(self):
        pins = {path.name: "c" * 64 for _, path in LAUNCHER_ARTIFACTS}
        root, report, overflow = admission_session(self.binding, pins)
        self.assertTrue(admission_verified(self.binding, root, report, overflow, pins))
        for change in ({"receiver_uid_map": "0 0 65536"}, {"receiver_pid": 111}, {"peer_host_euid": 65534},
                       {"receiver_fork_us": 109}, {"receiver_exec_us": 113}, {"peercred_read_ns": 119999 + 1000},
                       {"socket": {}}, {"window_sha256": "a" * 64}, {"bytes_sent": False}, {"connect_ns": 2}):
            with self.subTest(change=change):
                self.assertFalse(admission_verified(self.binding, root, report, overflow | change, pins))
        for change in ({"cpu_loss_after": {}}, {"cpu_loss_before": {"cpu0": {"overrun": 1}}}):
            altered = deepcopy(report)
            altered["window"]["trace"].update(change)
            witness = overflow | {"window_sha256": hashlib.sha256(encode(altered["window"])).hexdigest()}
            with self.subTest(change=change):
                self.assertFalse(admission_verified(self.binding, root, altered, witness, pins))

    def test_write_coverage_requires_complete_intervals_and_secret_state_checks_at_actual_destinations(self):
        desktop, observation = desktop_session(self.binding)
        self.assertTrue(desktop_lifetime_verified(desktop, observation))
        for target, changes in (
                ("writes", {"lost_after": 1}), ("writes", {"sequence_after": 1}), ("writes", {"start_ns": 11000}),
                ("writes", {"includes_descendants": False}), ("writes", {"covered_mutations": ["regular-write"]}),
                ("destination", {"size": 33}), ("destination", {"approval_state_matches": {"cookie": 1}}),
                ("destination", {"object": [1, 122]}), ("native", {"attachment": "cross-platform"}),
                ("destination", {"time_ns": 60001}), ("browser", {"time_ns": 9000}),
                ("first_open", {"time_ns": 35000}),
                ("assertion", {"flags": 1}), ("assertion", {"credential_sha256": "9" * 64}),
                ("device", {"guest_exclusive": False}), ("store", {"agent": {"errno": 13}})):
            altered = deepcopy(observation)
            item = {"writes": altered["platform"]["writes"], "destination": altered["platform"]["writes"]["events"][-1],
                    "first_open": altered["native"]["store"]["human_before"], "browser": altered["platform"]["writes"]["events"][0],
                    "native": altered["native"], "device": altered["device"], "store": altered["native"]["store"],
                    "assertion": altered["native"]["assertion"]}[target]
            item.update(changes)
            with self.subTest(target=target, changes=changes):
                self.assertFalse(desktop_lifetime_verified(desktop, altered))
