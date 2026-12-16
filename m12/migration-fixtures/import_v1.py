"""Stage a pinned V1 Cypher export through the scoped V2 knowledge import service."""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from runtime_bom import _pin, _read_regular

ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "m0/writ_m0/audit"))
from cypher import parse_corpus
sys.path.insert(0, str(ROOT / "m9"))
from knowledge_import import MAX_BYTES, MAX_FILES, transfer

# The audited V1 dump has no tenant. A source owner binds the entire export to a
# single destination tenant; each node must name that same (unmapped) project.
ID_FIELDS = {"Abstraction": "abstraction_id", "AntiPattern": "antipattern_id",
             "Category": "category_id", "ForbiddenResponse": "forbidden_id", "Phase": "phase_id",
             "Playbook": "playbook_id", "PressureScenario": "scenario_id",
             "Rationalization": "rationalization_id", "Rule": "rule_id", "Skill": "skill_id",
             "SubagentRole": "role_id", "Technique": "technique_id", "WorkedExample": "example_id",
             "Decision": "decision_id", "Approval": "approval_id"}
SID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
LEGACY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
TEXT_FIELDS = {"statement", "summary", "description", "body", "rationale", "title", "name",
               "evidence", "last_validated", "provenance", "source_attribution", "source_origin",
               "source_commit", "staleness_window", "confidence"}
RELATIONS = {"ABSTRACTS", "ATTACHED_TO", "BELONGS_TO", "CONTAINS", "COUNTERS", "DEMONSTRATES",
             "DEPENDS_ON", "DISPATCHES", "GATES", "INVOKES", "PRECEDES", "PRESSURE_TESTS",
             "RELATED_TO", "SUPPLEMENTS", "TEACHES", "SUPPORTS", "CONTRADICTS", "DERIVED_FROM"}


# Property names and value shapes of the audited V1 dump. Refuse any
# extension until its scope, disclosure and retention semantics are mapped.
COMMON = set("authority body confidence domain evidence last_validated provenance rationale scope "
             "source_origin staleness_window statement times_seen_negative times_seen_positive trigger".split())
TAGGED = {"category", "source_attribution", "tags"}
EXTRA = {
    "Abstraction": "compression_ratio rule_count summary",
    "AntiPattern": "action_triggers counter_nodes floor_modes named_in severity trigger_keywords",
    "Category": "description name parent routes",
    "ForbiddenResponse": "always_on forbidden_phrases severity what_to_say_instead",
    "Phase": "description name parent_playbook_id position",
    "Playbook": "action_triggers always_on dispatched_roles floor_modes phase_ids preconditions severity source_commit trigger_keywords",
    "PressureScenario": "difficulty expected_compliance failure_patterns prompt rule_under_test",
    "Rationalization": "attached_to counter thought",
    "Rule": "always_on applicability_scope enforcement mandatory mechanical_enforcement_path pass_example rationalization_counters red_flag_thoughts severity trigger_keywords violation",
    "Skill": "action_triggers always_on floor_modes severity source_commit trigger_keywords",
    "SubagentRole": "description dispatched_by effort_preference model_preference name prompt_template tools write_scope",
    "Technique": "action_triggers floor_modes severity trigger_keywords",
    "WorkedExample": "applied_skill before linked_skill result title",
    # Private historical classes: accept only the explicit archival shape.
    "Decision": "body",
    "Approval": "body",
}
LIST_FIELDS = set("action_triggers applicability_scope counter_nodes dispatched_by dispatched_roles failure_patterns floor_modes "
                  "forbidden_phrases phase_ids preconditions rationalization_counters red_flag_thoughts routes tags trigger_keywords write_scope".split())
INTEGER_FIELDS = {"position", "rule_count", "staleness_window", "times_seen_negative", "times_seen_positive"}


def validate_properties(label, props):
    allowed = {"_dump_id", "tenant", "project", ID_FIELDS[label]} | set(EXTRA[label].split())
    if label not in {"Abstraction", "Decision", "Approval"}:
        allowed |= COMMON
        if label != "Category":
            allowed |= TAGGED
    if props.keys() - allowed:
        raise ValueError("unmapped V1 property or lifecycle control")
    for key, value in props.items():
        if key in {"mandatory", "always_on"}:
            valid = type(value) is bool
        elif key in INTEGER_FIELDS:
            valid = type(value) is int and 0 <= value <= 2**53 - 1
        elif key == "compression_ratio":
            valid = type(value) in (float, int) and math.isfinite(value) and value >= 0
        elif key in LIST_FIELDS and not (key == "rationalization_counters" and isinstance(value, str)):
            valid = isinstance(value, list) and all(type(item) is str for item in value)
        else:
            valid = type(value) is str
        if not valid:
            raise ValueError("unmapped V1 property value type")
    if "scope" in props and props["scope"] not in {"component", "task", "session", "entity", "global", "slice"}:
        raise ValueError("unknown V1 scope semantics")


CLAIM_FIELDS = {"mandatory", "always_on", "enforcement", "mechanical_enforcement_path"}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()


def digest(data):
    return sha256(data).hexdigest()


def transform(raw, commit, pin, tenant, project):
    if (len(raw) > MAX_BYTES or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or not SID.fullmatch(tenant) or not SID.fullmatch(project) or digest(raw) != _pin(pin)):
        raise ValueError("export differs from its admitted source binding")
    corpus = parse_corpus(raw.decode("utf-8"))
    if not 0 < len(corpus.nodes) <= MAX_FILES or len(corpus.edges) > 65536:
        raise ValueError("export exceeds supported catalog bounds")
    scope = {"tenant": tenant, "project": project}
    origin = {"commit": commit, "export_sha256": pin}
    documents = {}
    public_ids = set()
    for node in corpus.nodes:
        props = node.props
        key = node.dump_id
        if (not isinstance(key, str) or not LEGACY_ID.fullmatch(key) or key in documents
                or node.label not in ID_FIELDS or props.get("project") != project
                or props.get("tenant", tenant) != tenant):
            raise ValueError("duplicate, unsupported or foreign V1 node")
        validate_properties(node.label, props)
        id_field = ID_FIELDS[node.label]
        public_id = props.get(id_field)
        if id_field in props:
            if (not isinstance(public_id, str) or not LEGACY_ID.fullmatch(public_id)
                    or (node.label, public_id) in public_ids):
                raise ValueError("invalid or ambiguous V1 semantic identity")
            public_ids.add((node.label, public_id))
        # Approval phrases and prior decisions are kept by source commitment
        # only. Old approvals never become grants or implicit Recall consent.
        held = node.label in {"Approval", "Decision"}
        claims = sorted(CLAIM_FIELDS & props.keys())
        document = {
            "contract": "writ-v1-catalog-record/1", "scope": scope, "origin": origin,
            "legacy_id": key, "label": node.label, "source_record_sha256": digest(encoded(props)),
            "public_identity": {id_field: public_id} if public_id is not None else None,
            "disposition": {"Approval": "archive", "Decision": "review_required"}.get(
                node.label, "advisory_knowledge"),
            "content": {} if held else {k: props[k] for k in TEXT_FIELDS & props.keys()},
            "legacy_metadata": {} if held else {
                k: v for k, v in props.items()
                if k not in TEXT_FIELDS | CLAIM_FIELDS | {"_dump_id", "tenant", "project", id_field}
            },
            "quarantined_claims": claims, "relationships": [],
        }
        documents[key] = document
    seen = set()
    for edge in corpus.edges:
        if edge.props.keys() - {"project", "tenant"}:
            raise ValueError("unmapped V1 relationship property or lifecycle control")
        identity = (edge.src, edge.rel, edge.dst)
        if (edge.rel not in RELATIONS or identity in seen or edge.src not in documents or edge.dst not in documents
                or edge.props.get("project", project) != project or edge.props.get("tenant", tenant) != tenant):
            raise ValueError("duplicate, unresolved or foreign V1 relationship")
        seen.add(identity)
        held = any(documents[key]["disposition"] != "advisory_knowledge" for key in (edge.src, edge.dst))
        documents[edge.src]["relationships"].append({
            "source": edge.src, "type": edge.rel, "target": edge.dst,
            "properties_sha256": digest(encoded(edge.props)), "disposition": "review_required" if held else "advisory",
        })
    files = []
    for key, doc in sorted(documents.items()):
        doc["relationships"].sort(key=lambda e: (e["type"], e["target"]))
        # Never use input-provided identifiers as paths.
        files.append((f"records/{digest(key.encode())}.json", encoded(doc)))
    if sum(len(payload) for _, payload in files) > MAX_BYTES:
        raise ValueError("transformed catalog exceeds the import byte limit")
    return files, {"contract": "writ-v1-catalog-review/1", "scope": scope, "origin": origin,
                   "nodes": len(files), "relationships": len(seen),
                   "manifest_sha256": digest(encoded([[path, digest(data)] for path, data in files])),
                   "archived_approvals": len(corpus.by_label("Approval")),
                   "held_decisions": len(corpus.by_label("Decision"))}


def export_blob(repo, commit, pin):
    """Read the exact legacy corpus blob. Ignore uncommitted files and Git replacements."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("expected a full V1 commit ID")
    command = ["git", "--no-replace-objects", "-C", str(repo)]
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    def git(*args):
        return subprocess.check_output(command + list(args), env=env)
    if git("cat-file", "-t", commit).strip() != b"commit":
        raise ValueError("V1 source is not a commit")
    entry = git("ls-tree", commit, "--", "writ-corpus.cypher").split()
    if len(entry) != 4 or entry[:2] != [b"100644", b"blob"] or entry[3] != b"writ-corpus.cypher":
        raise ValueError("missing regular V1 corpus in the selected commit")
    blob = entry[2].decode("ascii")
    size = int(git("cat-file", "-s", blob))
    if not 0 < size <= MAX_BYTES:
        raise ValueError("V1 corpus exceeds the import limit")
    with subprocess.Popen(command + ["cat-file", "blob", blob], stdout=subprocess.PIPE, env=env) as process:
        raw = process.stdout.read(size + 1)
        if len(raw) != size:
            process.kill()
            raise ValueError("Git export length differs from its blob header")
        if process.wait() != 0:
            raise ValueError("Git could not read the complete export")
    if digest(raw) != _pin(pin):
        raise ValueError("V1 export differs from the approved source digest")
    return raw


def stage(args):
    files, review = transform(_read_regular(args.export, MAX_BYTES), args.source_commit,
                              args.export_sha256, args.tenant, args.project)
    if args.command == "preview":
        return review
    if _pin(args.review_sha256) != digest(encoded(review)):
        raise ValueError("transformation differs from the approved review")
    def send(action, **fields):
        op = ("knowledge.refresh." if args.predecessor else "knowledge.import.") + action
        request = {"version": "/manage/v1", "scope": review["scope"], "operation": op, **fields}
        response = subprocess.run([args.management, "curate", args.management_db, args.credential],
                                  input=encoded(request), capture_output=True, check=False)
        if response.returncode:
            raise ValueError(f"knowledge service refused {action}")
        doc = json.loads(response.stdout)
        if doc.get("ok") is not True:
            raise ValueError(f"knowledge service refused {action}")
        return doc["result"]
    # A second export for the same source commit has the same source/version
    # and conflicts unless an exact request replay can return its audit receipt.
    result = transfer("v1-corpus", args.source_commit, args.attempt, args.predecessor,
                      "repository", files, send)
    return {"review": review, "knowledge_receipt": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="write a verified read-only V1 Git export to stdout")
    export.add_argument("--repo", type=Path, required=True)
    export.add_argument("--source-commit", required=True)
    export.add_argument("--export-sha256", required=True)
    for name in ("preview", "stage"):
        action = sub.add_parser(name)
        action.add_argument("export", type=Path)
        for option in ("source-commit", "export-sha256", "tenant", "project"):
            action.add_argument("--" + option, required=True)
        if name == "stage":
            for option in ("review-sha256", "management-db", "credential"):
                action.add_argument("--" + option, required=True)
            action.add_argument("--management", default=str(ROOT / "bin/writ-manage-local"))
            action.add_argument("--attempt", type=int, default=1)
            action.add_argument("--predecessor", help="published predecessor reference for an authorized refresh")
    args = parser.parse_args()
    try:
        if args.command == "export":
            sys.stdout.buffer.write(export_blob(args.repo, args.source_commit, args.export_sha256))
            return
        if getattr(args, "attempt", 1) < 1:
            raise ValueError("expected a positive attempt")
        report = stage(args)
        if args.command == "preview":
            report = {"review": report, "review_sha256": digest(encoded(report))}
        print(json.dumps(report, sort_keys=True))
    except (ValueError, OSError, KeyError, TypeError, RecursionError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
