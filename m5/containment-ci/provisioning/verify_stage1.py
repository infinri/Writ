"""Read-only verification of Stage 1 and a controlled missing/failed-result test PR."""
import argparse
import json
import re
import subprocess
from urllib.parse import quote
from writ_ruleset import ACTIONS_APP, CONTAINMENT, ORDINARY, ruleset

REPO = "infinri/Writ"
BRANCH = "v2/architecture-rebuild"
PUBLISHER_STATES = {"failed": "failure", "pending": "pending", "success": "success"}
SHA = re.compile("[a-f0-9]{40}")
RUN_ID = re.compile("[a-f0-9]{64}")


def get(path):
    output = subprocess.check_output(["gh","api","--hostname","github.com","--method","GET",
                                      f"repos/{REPO}/{path}"], timeout=30)
    return json.loads(output)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_rules(actual, app):
    expected = ruleset(app)
    for name in ("name","target","enforcement","conditions","bypass_actors"):
        require(actual.get(name)==expected[name], "unexpected Stage 1 "+name)
    bytype = {r["type"]:r for r in actual["rules"]}
    for rule in expected["rules"]:
        require(rule["type"] in bytype, "missing Stage 1 rule")
        params = bytype[rule["type"]].get("parameters",{})
        for name,value in rule.get("parameters",{}).items():
            if name=="required_status_checks":
                observed = {(c["context"],c.get("integration_id")) for c in params[name]}
                required = {(c["context"],c["integration_id"]) for c in value}
                require(required <= observed,"missing or unpinned required check")
            else:
                require(params.get(name)==value,"unexpected rule parameter "+name)


def containment_statuses(sha):
    status = get(f"commits/{sha}/status?per_page=100")
    require(status["total_count"] == len(status["statuses"]), "truncated commit statuses")
    return [entry for entry in status["statuses"] if entry["context"] == CONTAINMENT]


def verify_pr(pr_number, test_sha, expected, app, *, run_id=None, stale_sha=None):
    require(SHA.fullmatch(test_sha), "invalid SHA")
    if expected in PUBLISHER_STATES or expected == "stale":
        require(isinstance(run_id, str) and RUN_ID.fullmatch(run_id),
                "publisher readback requires the exact run ID")
    else:
        require(run_id is None, "run ID applies to publisher readback only")
    if expected == "stale":
        require(isinstance(stale_sha, str) and SHA.fullmatch(stale_sha) and stale_sha != test_sha,
                "stale rehearsal requires a distinct previously qualified SHA")
    else:
        require(stale_sha is None, "previous SHA applies to stale readback only")
    rule_id, = [r["id"] for r in get("rulesets?per_page=100") if r["name"]==ruleset(app)["name"]]
    verify_rules(get("rulesets/"+str(rule_id)),app)
    active=get("rules/branches/"+quote(BRANCH,safe=""))
    require(any(r.get("ruleset_id")==rule_id and r["type"]=="required_status_checks" for r in active),
            "required checks not effective for branch")
    pr=get(f"pulls/{pr_number}")
    require(pr["state"]=="open" and not pr["draft"] and pr["base"]["ref"]==BRANCH
            and pr["base"]["repo"]["full_name"]==REPO
            and pr["head"]["repo"]["full_name"]==REPO and pr["mergeable"] is True
            and pr["mergeable_state"]==("clean" if expected=="success" else "blocked"),
            "unexpected mergeability state for rehearsal")
    require(test_sha==pr["merge_commit_sha"],"rehearsal must exercise the current synthetic merge SHA")
    commit=get(f"commits/{test_sha}")
    require(commit["sha"] == test_sha and
            [p["sha"] for p in commit["parents"]]==[pr["base"]["sha"],pr["head"]["sha"]],
            "test merge does not bind the current base and head")
    runs=get(f"commits/{test_sha}/check-runs?filter=latest&per_page=100")
    require(runs["total_count"]==len(runs["check_runs"]),"truncated check runs")
    for name in ORDINARY:
        matches=[r for r in runs["check_runs"] if r["name"]==name and r["app"]["id"]==ACTIONS_APP]
        require(len(matches)==1 and matches[0]["conclusion"]=="success","ordinary check unavailable: "+name)
    require(not any(r["name"]==CONTAINMENT for r in runs["check_runs"]),"unexpected Checks API containment run")
    matches = containment_statuses(test_sha)
    if expected in {"absent", "stale"}:
        require(not matches,"containment result exists")
    else:
        state = PUBLISHER_STATES.get(expected, "success")
        require(len(matches) == 1 and matches[0]["state"] == state, "unexpected containment status")
        from_publisher = matches[0]["creator"]["login"] == "infinri-writ-containment[bot]"
        require(from_publisher == (expected != "wrong-app"), "unexpected containment producer")
        if from_publisher:
            require(matches[0].get("description") == "M5a-12 " + run_id,
                    "containment status belongs to a different attempt")
    result = {"pr":pr_number,"sha":test_sha,"containment":expected,"merge_state":pr["mergeable_state"],
              "ruleset_id":rule_id,"publisher_app_id":app,"six_ordinary_green":True,"run_id":run_id}
    if expected == "stale":
        previous = containment_statuses(stale_sha)
        require(len(previous) == 1 and previous[0]["state"] == "success"
                and previous[0]["creator"]["login"] == "infinri-writ-containment[bot]"
                and previous[0].get("description") == "M5a-12 " + run_id,
                "previous SHA lacks success from the exact publisher attempt")
        result["stale_sha"] = stale_sha
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("publisher_app_id",type=int)
    cli.add_argument("pr",type=int)
    cli.add_argument("tested_sha")
    cli.add_argument("expected",choices=["absent","failed","pending","success","stale","wrong-app"])
    cli.add_argument("--run-id", help="exact controller admission ID for publisher readback")
    cli.add_argument("--stale-sha", help="previously qualified SHA for the stale rehearsal")
    args=cli.parse_args()
    print(json.dumps(verify_pr(args.pr,args.tested_sha,args.expected,args.publisher_app_id,
                               run_id=args.run_id, stale_sha=args.stale_sha),indent=2))
