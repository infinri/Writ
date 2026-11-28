"""Plan a fixture migration from checked export bytes without executing it."""

import hashlib
import json
import re

PLAN_CONTRACT = "writ-v1-migration-plan-fixture/1"

LABELS = {
    "doctrine": "advisory_knowledge",
    "enforcement": "quarantine",
    "approval": "archive",
    "decision": "review_required",
}
EDGE_TYPES = {"RELATED_TO", "SUPPORTS", "CONTRADICTS", "DERIVED_FROM"}


def exact_fields(record, fields):
    if type(record) is not dict or record.keys() != fields:
        raise ValueError("unexpected fixture record fields")


def identifier(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise ValueError("invalid fixture identifier")
    return value


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate fixture field")
        result[key] = value
    return result


def plan_export(raw, *, source_commit, source_digest, tenant, project):
    """Verify exact synthetic input bytes and return a deterministic dry-run plan."""
    if (type(source_commit) is not str or not re.fullmatch(r"[0-9a-f]{40}", source_commit)
            or hashlib.sha256(raw).hexdigest() != source_digest):
        raise ValueError("fixture export differs from reviewed source binding")
    tenant = identifier(tenant)
    project = identifier(project)
    export = json.loads(raw, object_pairs_hook=unique_fields)
    exact_fields(export, {"source_commit", "records", "relationships"})
    if export["source_commit"] != source_commit:
        raise ValueError("fixture export commit differs from reviewed source binding")
    if type(export["records"]) is not list or type(export["relationships"]) is not list:
        raise ValueError("fixture export records and relationships must be lists")

    records = {}
    for record in export["records"]:
        exact_fields(record, {"id", "kind", "tenant", "project"})
        legacy_id = identifier(record["id"])
        if (legacy_id in records or not isinstance(record["kind"], str) or record["kind"] not in LABELS
                or (record["tenant"], record["project"]) != (tenant, project)):
            raise ValueError("duplicate, unsupported or out-of-scope fixture record")
        records[legacy_id] = LABELS[record["kind"]]

    links = set()
    relationships = []
    for relationship in export["relationships"]:
        exact_fields(relationship, {"type", "source", "target"})
        edge_type = relationship["type"]
        source = identifier(relationship["source"])
        target = identifier(relationship["target"])
        if (not isinstance(edge_type, str) or edge_type not in EDGE_TYPES
                or source not in records or target not in records):
            raise ValueError("unsupported or unresolved fixture relationship")
        key = (edge_type, source, target)
        if key in links:
            raise ValueError("duplicate fixture relationship")
        links.add(key)
        disposition = "review_required"
        if records[source] == records[target] == "advisory_knowledge":
            disposition = "advisory_knowledge"
        relationships.append((*key, disposition))

    return {
        "contract": PLAN_CONTRACT,
        "source_commit": source_commit,
        "source_sha256": source_digest,
        "tenant": tenant,
        "project": project,
        "records": [{"legacy_id": key, "disposition": value} for key, value in sorted(records.items())],
        "relationships": [
            {"type": kind, "source": src, "target": dst, "disposition": disposition}
            for kind, src, dst, disposition in sorted(relationships)
        ],
    }
