import unittest
from writ_ruleset import ACTIONS_APP, CONTAINMENT, ORDINARY, ruleset


class WritRulesetTest(unittest.TestCase):
    def test_contexts_sources_and_scope(self):
        policy = ruleset(917)
        self.assertEqual(policy["conditions"]["ref_name"]["include"], ["refs/heads/v2/architecture-rebuild"])
        self.assertEqual(ruleset(917, promotion=True)["conditions"]["ref_name"]["include"][-1], "refs/heads/main")
        self.assertEqual(policy["bypass_actors"], [])
        params = next(r["parameters"] for r in policy["rules"] if r["type"] == "required_status_checks")
        self.assertTrue(params["strict_required_status_checks_policy"])
        checks = params["required_status_checks"]
        self.assertEqual(len(checks), 7)
        self.assertEqual([c["context"] for c in checks[:6]], list(ORDINARY))
        self.assertEqual({c["integration_id"] for c in checks[:6]}, {ACTIONS_APP})
        self.assertEqual(checks[-1], {"context": CONTAINMENT, "integration_id": 917})

    def test_reject_unbound_or_shared_source(self):
        for value in (0, -1, True, ACTIONS_APP):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ruleset(value)
