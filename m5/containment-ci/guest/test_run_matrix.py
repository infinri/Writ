import time
import unittest

from run_matrix import observe


class ObservationTest(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.probe = {"id": "P-OPENAT2", "status": "ok", "observations": {"type": "ext4"},
                      "negative_control": {"kind": "runtime", "result": "failed_as_expected"}}
        self.report = {"contract": "writ-readiness/1", "uid": 45, "observed_at": self.now,
                       "probes": [self.probe]}
        self.required = {"P-OPENAT2-POSITIVE", "P-OPENAT2-CONTROL", "P-AGENT-DESKTOP-POSITIVE"}

    def test_only_observed_rows_are_mapped(self):
        results = observe(self.report, self.required, job=False, uid=45, started=self.now)
        self.assertEqual(set(results), {"P-OPENAT2-POSITIVE", "P-OPENAT2-CONTROL"})
        self.probe["negative_control"]["kind"] = "vm_trial"
        self.assertEqual(set(observe(self.report, self.required, job=False, uid=45, started=self.now)),
                         {"P-OPENAT2-POSITIVE"})

    def test_malformed_measurements_cannot_award_rows(self):
        for field, malformed in (
            ("observations", [["type", "ext4"]]),
            ("observations", {"type": True}),
            ("negative_control", "failed_as_expected"),
            ("negative_control", {"kind": "runtime", "result": True}),
            ("status", ["ok"]),
        ):
            with self.subTest(field=field, malformed=malformed):
                self.report["probes"] = [dict(self.probe, **{field: malformed})]
                with self.assertRaisesRegex(ValueError, "invalid probe result"):
                    observe(self.report, self.required, job=False, uid=45, started=self.now)

    def test_wrong_identity_stale_and_duplicate_are_rejected(self):
        for uid, started in ((46, self.now), (45, self.now + 1)):
            with self.assertRaises(ValueError):
                observe(self.report, self.required, job=False, uid=uid, started=started)
        self.report["probes"].append(self.probe)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            observe(self.report, self.required, job=False, uid=45, started=self.now)

    def test_direct_job_report_cannot_award_launcher_mediated_result(self):
        self.probe["id"] = "P-FS"
        results = observe(self.report, {"P-FS-POSITIVE"}, job=True, uid=45, started=self.now)
        self.assertEqual(results, {})

    def test_standalone_delegation_cannot_award_launcher_cgroup_rows(self):
        self.probe["id"] = "P-CGROUP"
        results = observe(self.report, {"P-CGROUP-POSITIVE", "P-CGROUP-CONTROL"},
                          job=False, uid=45, started=self.now)
        self.assertEqual(results, {})


    def test_generic_report_cannot_award_specialized_rows(self):
        for name in ("P-AGENT-DESKTOP", "P-JOB-DENY", "P-JOB-IDENTITY", "P-JOB-SERIAL", "P-LAUNCHER-ADMIT"):
            with self.subTest(probe=name):
                self.probe["id"] = name
                self.assertEqual(observe(self.report, {name + "-POSITIVE", name + "-CONTROL"},
                                         job=False, uid=45, started=self.now), {})
