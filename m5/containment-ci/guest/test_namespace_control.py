from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from namespace_control import ordinary_network_result, ordinary_pid_result, proc_readonly, same_abstract_peer


class NamespaceControlTest(unittest.TestCase):
    def test_comparison_peer_is_a_distinct_child_of_the_exact_job(self):
        job = dict(unit="writ-job-launcher@7.service", workload_pid=74, workload_start_ticks="116",
                   direct_pid=72, launcher_pid=71)
        group = "0::/writ.slice/writ-jobs.slice/writ-job-launcher@7.service/job"
        peer = dict(cgroup=group, parent_pid=74, pid=76, start_ticks="118")
        self.assertTrue(same_abstract_peer(peer, job))
        for changed in (dict(parent_pid=73), dict(cgroup=group.removesuffix("/job")),
                        dict(pid=72), dict(start_ticks="115")):
            self.assertFalse(same_abstract_peer(peer | changed, job))

    def test_inherited_proc_must_be_exactly_one_readonly_proc_root(self):
        row = "72 69 0:29 / /proc ro,nosuid,nodev,noexec,relatime - proc proc rw"
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / "mountinfo"
            path.write_text(row + "\n")
            self.assertTrue(proc_readonly(path))
            for changed in (row.replace("ro,", "rw,"), row.replace(" / /proc ", " /other /proc "),
                            row.replace(" - proc ", " - tmpfs "), row + "\n" + row):
                path.write_text(changed + "\n")
                self.assertFalse(proc_readonly(path))

    def test_ordinary_restoration_cannot_share_the_measured_namespace(self):
        network = dict(netns="net:[42]", interfaces="lo,", routes="0", external="no-route",
                       abstract="absent", abstract_connect="refused")
        pid = dict(pidns="pid:[42]", processes="2", proc="absent", signal="refused")
        self.assertTrue(ordinary_network_result(network, "net:[71]"))
        self.assertTrue(ordinary_pid_result(pid, "pid:[71]"))
        self.assertFalse(ordinary_network_result(network, "net:[42]"))
        self.assertFalse(ordinary_pid_result(pid, "pid:[42]"))
        self.assertFalse(ordinary_pid_result(pid | dict(proc="visible"), "pid:[71]"))
