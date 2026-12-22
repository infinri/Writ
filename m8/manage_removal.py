"""Decode the durable authority's grace-window removal history."""
import re

from recall_fixture import digest, identifier, timestamp


def pending_removals(events, revision):
    pending = {}
    removed = set()
    operations = set()
    previous = 0
    for event in events:
        if not isinstance(event, dict) or set(event) != {
            "memory_id", "head_revision", "evidence_sha256", "step", "actor",
            "at", "delete_after", "committed_revision", "operation_id",
        }:
            raise ValueError("invalid Recall removal event")
        key = event["memory_id"]
        identifier(key)
        identifier(event["operation_id"])
        reference = event["evidence_sha256"]
        if type(reference) is not str or not reference.startswith("sha256:"):
            raise ValueError("invalid Recall removal evidence")
        digest(reference[7:])
        for member in ("at", "delete_after", "head_revision", "committed_revision"):
            timestamp(event[member])
        if (event["head_revision"] < 1 or not previous < event["committed_revision"] <= revision
                or key in removed or event["operation_id"] in operations
                or type(event["actor"]) is not str or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", event["actor"])):
            raise ValueError("invalid Recall removal history")
        operations.add(event["operation_id"])
        previous = event["committed_revision"]
        if event["step"] == "schedule":
            if key in pending or event["delete_after"] != event["at"] + 7 * 86400:
                raise ValueError("invalid Recall grace window")
            pending[key] = event
        elif event["step"] in ("undo", "finalize"):
            prior = pending.pop(key, None)
            if (prior is None or event["at"] < prior["at"]
                    or any(prior[name] != event[name] for name in ("delete_after", "head_revision", "evidence_sha256"))
                    or (event["step"] == "finalize") != (event["at"] >= prior["delete_after"])):
                raise ValueError("invalid Recall removal transition")
            if event["step"] == "finalize":
                removed.add(key)
        else:
            raise ValueError("unknown Recall removal phase")
    return pending
