"""Render the proposed public Writ branch ruleset locally. Performs no API writes."""
import argparse
import json

ORDINARY = (
    "V2 documentation and schemas",
    "Production Rust workspace (writ-kernel, writ-broker, writ-ledger-sqlite)",
    "M0 reference harness and audit drift",
    "M1 Rust prototype parity (functional, no benchmarks)",
    "M1 Go prototype parity (functional, no benchmarks)",
    "M1 property and differential tests (required; seeded CI profile)",
)
ACTIONS_APP = 15368
CONTAINMENT = "writ/isolated-containment"


def ruleset(publisher_app_id, *, promotion=False):
    if type(publisher_app_id) is not int or publisher_app_id <= 0 or publisher_app_id == ACTIONS_APP:
        raise ValueError("a distinct, verified containment publisher App ID is required")
    refs = ["refs/heads/v2/architecture-rebuild"]
    if promotion:
        refs.append("refs/heads/main")
    checks = [{"context": name, "integration_id": ACTIONS_APP} for name in ORDINARY]
    checks.append({"context": CONTAINMENT, "integration_id": publisher_app_id})
    return {
        "name": "Writ M5a verified changes", "target": "branch", "enforcement": "active",
        "bypass_actors": [], "conditions": {"ref_name": {"include": refs, "exclude": []}},
        "rules": [
            {"type": "deletion"}, {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {
                "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False,
                "require_code_owner_review": False, "require_last_push_approval": False,
                "required_review_thread_resolution": False}},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": True, "required_status_checks": checks}}
        ]
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("publisher_app_id", type=int)
    parser.add_argument("--promotion", action="store_true", help="also cover main after promotion rehearsal")
    args = parser.parse_args()
    print(json.dumps(ruleset(args.publisher_app_id, promotion=args.promotion), indent=2))
