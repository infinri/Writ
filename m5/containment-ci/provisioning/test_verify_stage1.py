import unittest
from unittest.mock import patch

from verify_stage1 import REPO, BRANCH, verify_pr
from writ_ruleset import ACTIONS_APP, CONTAINMENT, ORDINARY, ruleset


class StageOneReadbackTest(unittest.TestCase):
    def setUp(self):
        self.sha="a"*40
        self.run_id="c"*64
        self.producer=917
        self.status={"total_count":0,"statuses":[]}
        base="b"*40
        head="c"*40
        self.replies={
            "rulesets?per_page=100":[{"name":"Writ M5a verified changes","id":83}],
            "rulesets/83":ruleset(self.producer),
            "rules/branches/v2%2Farchitecture-rebuild":[{"ruleset_id":83,"type":"required_status_checks"}],
            "pulls/9":{"state":"open","draft":False,"base":{"ref":BRANCH,"sha":base,"repo":{"full_name":REPO}},
                       "head":{"repo":{"full_name":REPO},"sha":head},
                       "mergeable":True,"mergeable_state":"blocked","merge_commit_sha":self.sha},
            "commits/"+self.sha:{"sha":self.sha,"parents":[{"sha":base},{"sha":head}]},
            f"commits/{self.sha}/check-runs?filter=latest&per_page=100":{
                "total_count":6,"check_runs":[{"name":name,"app":{"id":ACTIONS_APP},"conclusion":"success"}
                                            for name in ORDINARY]},
            f"commits/{self.sha}/status?per_page=100":self.status}

    def verify(self,expected, *, run_id=None, stale_sha=None):
        with patch("verify_stage1.get",side_effect=self.replies.__getitem__):
            return verify_pr(9,self.sha,expected,self.producer,run_id=run_id,stale_sha=stale_sha)

    def test_require_exact_observation(self):
        self.assertTrue(self.verify("absent")["six_ordinary_green"])
        self.status.update(total_count=1,statuses=[{"context":CONTAINMENT,"state":"failure",
            "description":"M5a-12 " + self.run_id,
            "creator":{"login":"infinri-writ-containment[bot]"}}])
        self.assertEqual(self.verify("failed",run_id=self.run_id)["containment"],"failed")
        with self.assertRaises(ValueError):self.verify("absent")
        self.status["statuses"][0]["creator"]["login"]="infinri"
        with self.assertRaises(ValueError):self.verify("failed",run_id=self.run_id)

    def test_same_sha_publisher_status_from_previous_attempt_is_rejected(self):
        self.replies["pulls/9"]["mergeable_state"]="clean"
        self.status.update(total_count=1,statuses=[{"context":CONTAINMENT,"state":"success",
            "description":"M5a-12 " + self.run_id,
            "creator":{"login":"infinri-writ-containment[bot]"}}])
        with self.assertRaisesRegex(ValueError,"exact run ID"):
            self.verify("success")
        with self.assertRaisesRegex(ValueError,"different attempt"):
            self.verify("success",run_id="b"*64)
        self.assertEqual(self.verify("success",run_id=self.run_id)["run_id"],self.run_id)

    def test_open_merge_or_stale_base_cannot_demonstrate_block(self):
        self.replies["pulls/9"]["mergeable_state"]="clean"
        with self.assertRaises(ValueError):self.verify("absent")
        self.replies["pulls/9"]["mergeable_state"]="blocked"
        self.replies["pulls/9"]["base"]["sha"]="d"*40
        with self.assertRaises(ValueError):self.verify("absent")

    def test_stale_rehearsal_requires_prior_success_and_current_block(self):
        previous = "d" * 40
        status = {"context":CONTAINMENT,"state":"success","description":"M5a-12 " + self.run_id,
                  "creator":{"login":"infinri-writ-containment[bot]"}}
        self.replies[f"commits/{previous}/status?per_page=100"] = {"total_count":1,"statuses":[status]}
        self.assertEqual(self.verify("stale",run_id=self.run_id,stale_sha=previous)["stale_sha"], previous)
        with self.assertRaisesRegex(ValueError,"distinct previously qualified SHA"):
            self.verify("stale",run_id=self.run_id,stale_sha=self.sha)
        with self.assertRaisesRegex(ValueError,"exact publisher attempt"):
            self.verify("stale",run_id="b" * 64,stale_sha=previous)
        self.status.update(total_count=1,statuses=[status])
        with self.assertRaisesRegex(ValueError,"containment result exists"):
            self.verify("stale",run_id=self.run_id,stale_sha=previous)
