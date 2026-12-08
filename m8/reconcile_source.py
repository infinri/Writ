"""Mark Recall revisions that cite evidence from a committed knowledge-source erasure."""
import argparse
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from recall_fixture import GraphUnavailable, Scope, digest, identifier, timestamp


def reference(value):
    if type(value) is not str or not value.startswith("sha256:"):
        raise ValueError("invalid source digest")
    digest(value[7:])


def label(value, limit):
    if type(value) is not str or not 0 < len(value.encode()) <= limit or not value.isprintable():
        raise ValueError("invalid source receipt identity")


def review_revisions(events, revision):
    marked = set()
    purges = set()
    previous = 0
    for event in events:
        if type(event) is not dict or set(event) != {"purge_digest", "committed_revision", "revisions"}:
            raise ValueError("invalid Recall review event")
        digest(event["purge_digest"])
        committed = event["committed_revision"]
        timestamp(committed)
        if event["purge_digest"] in purges or not previous < committed <= revision:
            raise ValueError("invalid Recall review history")
        purges.add(event["purge_digest"])
        previous = committed
        if type(event["revisions"]) is not list or not event["revisions"]:
            raise ValueError("missing reviewed revisions")
        prior = None
        for key in event["revisions"]:
            if type(key) is not list or len(key) != 2:
                raise ValueError("invalid reviewed revision")
            memory, version = key
            identifier(memory)
            timestamp(version)
            if version < 1 or prior is not None and (memory, version) <= prior:
                raise ValueError("invalid reviewed revision order")
            prior = (memory, version)
            marked.add(prior)
    return marked


def _update(state, receipt, members, fingerprint):
    committed_at = receipt[-1]
    captures = {row["memory_id"]: row["at"] for row in state._capture_history}
    corrections = {(row["memory_id"], row["successor_revision"]): row["at"]
                   for row in state._correction_history}
    origins, links = {}, {}
    for memory in state._graph._memories.values():
        consent = memory.consent
        key = (consent.memory_id, consent.revision)
        if max(consent.granted_at, consent.evidence.observed_at, captures.get(key[0], 0),
               corrections.get(key, 0)) > committed_at:
            continue
        origin = (consent.evidence.source_id, consent.evidence.evidence_sha256)
        origins.setdefault(origin, set()).add(key)
        if consent.record_kind is not None:
            for ref in json.loads(memory.text)["evidence"]:
                links.setdefault(ref, set()).add(key)
    marked = set()
    for source, ref, exclusive in members:
        marked.update(origins.get((source, ref), ()))
        if exclusive:
            marked.update(links.get(ref, ()))
    if marked:
        state._revision += 1
        state._source_reviews.append({"committed_revision": state.revision,
                                      "purge_digest": fingerprint,
                                      "revisions": [list(key) for key in sorted(marked)]})


def reconcile(store, scope, policy, purge_id, max_state_bytes):
    """Consume one completed erasure from the service-owned rollback-journal database."""
    if store._binding.scope != scope or type(max_state_bytes) is not int or max_state_bytes <= 0:
        raise ValueError("invalid reconciliation scope or size")
    label(purge_id, 256)
    name = Path(policy)
    if not name.is_absolute() or not name.is_file() or name.is_symlink():
        raise GraphUnavailable("knowledge authority unavailable")
    parameters = (scope.tenant, scope.project, purge_id)
    with closing(sqlite3.connect(name.as_uri() + "?mode=ro", uri=True, timeout=0)) as owner:
        owner.execute("PRAGMA trusted_schema=OFF")
        owner.execute("PRAGMA query_only=ON")
        owner.execute("BEGIN")
        if (owner.execute("PRAGMA application_id").fetchone() != (1464553521,)
                or owner.execute("PRAGMA journal_mode").fetchone()[0] not in ("delete", "persist", "truncate")):
            raise GraphUnavailable("unexpected knowledge authority")
        receipts = owner.execute(
            "SELECT source_kind,source,prior_revision,prior_digest,checkpoint_revision,checkpoint_digest,"
            "generation,committed_at FROM knowledge_purge_receipts WHERE tenant=? AND project=? AND purge_id=? LIMIT 2",
            parameters).fetchall()
        if len(receipts) != 1:
            raise GraphUnavailable("no unique committed source purge")
        receipt = receipts[0]
        kind, source, before, before_digest, after, after_digest, generation, committed_at = receipt
        label(source, 4096)
        for number in (before, after, generation, committed_at):
            timestamp(number)
        reference(before_digest)
        reference(after_digest)
        if kind not in ("legacy", "import") or after <= before or before_digest == after_digest:
            raise GraphUnavailable("invalid source purge checkpoint")
        read_members = ("SELECT source_ref,digest,exclusive FROM knowledge_purge_members "
                        "WHERE tenant=? AND project=? AND purge_id=? ORDER BY source_ref,digest")
        stamp = sha256(b"writ-recall-source-erasure/1\0")
        stamp.update(json.dumps([parameters, receipt], separators=(",", ":")).encode() + b"\n")
        previous = None
        for row in owner.execute(read_members, parameters):
            origin, ref, exclusive = row
            label(origin, 4096)
            reference(ref)
            if type(exclusive) is not int or exclusive not in (0, 1) or previous == (origin, ref):
                raise GraphUnavailable("invalid committed source purge membership")
            previous = origin, ref
            stamp.update(json.dumps(row, separators=(",", ":")).encode() + b"\n")
        digest_hex = stamp.hexdigest()
        key = "source-purge-" + sha256(json.dumps(parameters).encode()).hexdigest()
        fingerprint = store._fingerprint(key, "source_erasure_review", None, {"purge_digest": digest_hex})
        return store._write(None, _update, receipt, owner.execute(read_members, parameters),
                            digest_hex, operation_id=key, fingerprint=fingerprint,
                            max_state_bytes=max_state_bytes)


def main():
    from durable_recall import SQLiteRecall
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "database", "tenant", "project", "generation"):
        parser.add_argument(name)
    parser.add_argument("max_state_bytes", type=int)
    parser.add_argument("purge_id")
    args = parser.parse_args()
    try:
        scope = Scope(args.tenant, args.project)
        store = SQLiteRecall(args.database, scope, args.generation)
        result = reconcile(store, scope, args.policy, args.purge_id, args.max_state_bytes)
    except (GraphUnavailable, OSError, ValueError, sqlite3.Error):
        print('{"error":"source_reconciliation_unavailable"}')
        return 1
    print(json.dumps(asdict(result), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
