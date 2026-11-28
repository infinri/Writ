import unittest

from attempt import render
from gate_evidence import DIGESTS, MANIFEST, REF, REPO
from prepare import WORKFLOW, bootstrap, check_group, group_payload


class ProvisioningTest(unittest.TestCase):
    def test_selected_group(self):
        group = group_payload(917)
        group.update(default=False, inherited=False)
        members = {"total_count": 1, "repositories": [{"id": 917}]}
        check_group(group, members, 917)
        for field, value in (("allows_public_repositories", True), ("restricted_to_workflows", False),
                             ("selected_workflows", [WORKFLOW, "unreviewed"]), ("inherited", True),
                             ("visibility", "all"), ("default", True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                check_group(dict(group, **{field: value}), members, 917)
        with self.assertRaises(ValueError):
            check_group(group, dict(members, total_count=2), 917)
        self.assertEqual(bootstrap()["ready_variable"]["value"], "0")

    def test_attempt_binding(self):
        record = {key: "a" * length for key, length in DIGESTS.items()}
        record.update(repo=REPO, ref=REF, pr=3, manifest_sha256=MANIFEST,
                      run_id="b" * 64, issued=100, expires=400)
        output = render(record)
        self.assertEqual(output["binding"], record)
        self.assertIn("name=writ-ci-" + record["run_id"], output["guest_marker"])
        for key, value in (("run_id", "../bad"), ("expires", 401)):
            bad = dict(record, **{key: value})
            with self.assertRaises(ValueError):
                render(bad)


if __name__ == "__main__":
    unittest.main()
