import unittest

from admission_trace import LAUNCHER, trace_summary


class AdmissionTraceTests(unittest.TestCase):
    def test_transient_fork_and_cgroup_are_retained_when_final_inventory_is_empty(self):
        attempt = "b" * 64
        def trace(*events):
            records = [f"tracing_mark_write: {attempt}-open",
                       "sched_process_fork: comm=systemd pid=1 child_comm=init child_pid=15",
                       f"sched_process_exec: filename={LAUNCHER} pid=15 old_pid=15",
                       *events, f"tracing_mark_write: {attempt}-close"]
            return ("".join("            task-12 [000] .....  123.120000: " + row + "\n" for row in records)).encode()
        clean = trace_summary(trace(), attempt)
        self.assertEqual(set(clean["executions"]), {"15"})
        self.assertEqual(clean["forking_launchers"], [])
        self.assertEqual(clean["job_cgroup_events"], [])
        group = "/writ.slice/writ-jobs.slice/writ-job-launcher@trial.service/job"
        dirty = trace_summary(trace("sched_process_fork: comm=writ-job-launch pid=15 child_comm=work child_pid=16",
                                    "cgroup_mkdir: root=0 id=2 level=4 path=" + group), attempt)
        self.assertEqual(dirty["forking_launchers"], ["15"])
        self.assertEqual(dirty["job_cgroup_events"], [{"event": "cgroup_mkdir", "path": group}])
        for malformed in (trace("unexpected"), trace("sched_process_fork: missing identity"),
                          trace().replace(b"-close", b"-open"), trace()[:-1]):
            with self.subTest(raw=malformed), self.assertRaises(ValueError):
                trace_summary(malformed, attempt)
