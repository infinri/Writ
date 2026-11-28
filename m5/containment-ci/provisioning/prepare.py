"""Render bootstrap requests locally or inspect an existing control plane with GET only."""
import argparse
import json
from pathlib import Path
import subprocess

POLICY = json.loads(Path(__file__).with_name("control-policy.json").read_text())
ORG = POLICY["organization"]
NAME = POLICY["repository"]
REPO = f"{ORG}/{NAME}"
BRANCH = POLICY["branch"]
WORKFLOW = f"{REPO}/{POLICY['workflow']}@refs/heads/{BRANCH}"


def get(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "--method", "GET", path], timeout=30
    ))


def group_payload(repository_id):
    if type(repository_id) is not int or repository_id <= 0:
        raise ValueError("expected the numeric ID of the created private repository")
    return {
        "name": POLICY["group"], "visibility": "selected",
        "selected_repository_ids": [repository_id], "allows_public_repositories": False,
        "restricted_to_workflows": True, "selected_workflows": [WORKFLOW]
    }


def bootstrap():
    return {
        "create_private_repository": {"name": NAME, "private": True, "auto_init": True,
                                      "has_wiki": False, "has_projects": False},
        "control_branch_protection": {
            "required_status_checks": None, "enforce_admins": True,
            "required_pull_request_reviews": {"dismiss_stale_reviews": False,
                                              "required_approving_review_count": 0},
            "restrictions": None, "allow_force_pushes": False, "allow_deletions": False
        },
        "actions_token": {"default_workflow_permissions": "read",
                          "can_approve_pull_request_reviews": False},
        "ready_variable": {"name": POLICY["ready_variable"], "value": "0"}
    }


def check(condition, message):
    if not condition:
        raise ValueError(message)


def check_group(group, members, repo_id):
    expected = group_payload(repo_id)
    for field in ("name", "visibility", "allows_public_repositories", "restricted_to_workflows", "selected_workflows"):
        check(group.get(field) == expected[field], f"runner group mismatch: {field}")
    check(group.get("default") is False and group.get("inherited") is False, "expected dedicated organization group")
    check(members.get("total_count") == 1 and [r["id"] for r in members["repositories"]] == [repo_id],
          "runner group repository selection differs")


def audit():
    repo = get(f"repos/{REPO}")
    check(repo["full_name"] == REPO and repo["owner"]["type"] == "Organization"
          and repo["visibility"] == "private" and not repo["fork"] and repo["default_branch"] == BRANCH,
          "unexpected repository ownership, visibility or branch")
    groups = get(f"orgs/{ORG}/actions/runner-groups?per_page=100")
    check(groups["total_count"] == len(groups["runner_groups"]), "runner group inventory truncated")
    group, = (g for g in groups["runner_groups"] if g["name"] == POLICY["group"])
    prefix = f"orgs/{ORG}/actions/runner-groups/{group['id']}"
    check_group(get(prefix), get(prefix + "/repositories"), repo["id"])
    protection = get(f"repos/{REPO}/branches/{BRANCH}/protection")
    reviews = protection["required_pull_request_reviews"]
    check(protection["enforce_admins"]["enabled"] and reviews["required_approving_review_count"] >= 0, "control branch review policy differs")
    check(not any(reviews.get("bypass_pull_request_allowances", {}).values()), "review bypass present")
    for key in ("allow_force_pushes", "allow_deletions"):
        check(protection[key]["enabled"] is False, f"control branch allows {key}")
    permissions = get(f"repos/{REPO}/actions/permissions/workflow")
    check(permissions == bootstrap()["actions_token"], "default token permissions differ")
    check(get(f"repos/{REPO}/actions/variables/{POLICY['ready_variable']}")["value"] == "0",
          "expected disabled readiness during provisioning")
    return {"repository_id": repo["id"], "runner_group_id": group["id"], "bootstrap_readback": "passed"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bootstrap")
    group_cmd = commands.add_parser("group")
    group_cmd.add_argument("repository_id", type=int)
    commands.add_parser("audit")
    args = parser.parse_args()
    if args.command == "audit":
        result = audit()
    elif args.command == "group":
        result = group_payload(args.repository_id)
    else:
        result = bootstrap()
    print(json.dumps(result, indent=2))
