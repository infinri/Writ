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


def edge_member(source, ref):
    return sha256(source.encode() + b"\0" + ref.encode()).hexdigest()


def edge_fences(events):
    fences = {}
    for event in events:
        fence = event.get("edge_fence")
        if fence is None:
            continue
        if type(fence) is not dict or set(fence) != {"through", "members"}:
            raise ValueError("invalid source edge fence")
        through, members = fence["through"], fence["members"]
        timestamp(through)
        if type(members) is not list or not members:
            raise ValueError("missing source edge membership")
        previous = None
        for member in members:
            digest(member)
            if previous is not None and member <= previous:
                raise ValueError("invalid source edge membership order")
            previous = member
            fences[member] = max(through, fences.get(member, 0))
    return fences


def erased_edge(fences, edge):
    if not fences:
        return False
    e = edge.evidence
    return e.observed_at <= fences.get(edge_member(e.source_id, e.evidence_sha256), -1)


def review_revisions(events, revision):
    marked = set()
    purges = set()
    previous = 0
    for event in events:
        if type(event) is not dict or set(event) - {"edge_fence"} != {"purge_digest", "committed_revision", "revisions"}:
            raise ValueError("invalid Recall review event")
        digest(event["purge_digest"])
        committed = event["committed_revision"]
        timestamp(committed)
        if event["purge_digest"] in purges or not previous < committed <= revision:
            raise ValueError("invalid Recall review history")
        purges.add(event["purge_digest"])
        previous = committed
        if type(event["revisions"]) is not list or not (event["revisions"] or event.get("edge_fence")):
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


def _update(state, receipt, members, fingerprint, max_state_bytes):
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
    membership = set()
    for source, ref, exclusive in members:
        membership.add(edge_member(source, ref))
        if len(membership) * 64 > max_state_bytes:
            raise GraphUnavailable("source edge fences exceed admitted Recall size")
        marked.update(origins.get((source, ref), ()))
        if exclusive:
            marked.update(links.get(ref, ()))
    if not membership and not marked:
        return
    graph = state._graph
    if membership:
        fences = dict.fromkeys(membership, committed_at)
        for origin, edges in list(graph._outgoing.items()):
            retained = tuple(edge for edge in edges if not erased_edge(fences, edge))
            if retained:
                graph._outgoing[origin] = retained
            else:
                del graph._outgoing[origin]

    # A separate successor event preserves any immutable revision marks
    # recorded before the worker also reconciled graph relationships.
    legacy_mark = any(event["purge_digest"] == fingerprint for event in state._source_reviews)
    event_id = sha256(b"writ-recall-edges/1\0" + fingerprint.encode()).hexdigest() if legacy_mark else fingerprint
    event = {"committed_revision": state.revision + 1, "purge_digest": event_id,
             "revisions": [list(key) for key in sorted(marked)] if not legacy_mark else []}
    if membership:
        event["edge_fence"] = {"through": committed_at, "members": sorted(membership)}
    state._source_reviews.append(event)
    state._revision += 1


def reconcile(store, scope, policy, purge_id, max_state_bytes):
    result, _ = _reconcile(store, scope, policy, purge_id, max_state_bytes)
    return result


def _reconcile(store, scope, policy, purge_id, max_state_bytes):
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
        # A pre-edge-reconciliation receipt remains an immutable commitment to
        # the original source evidence. The successor also covers graph cleanup.
        old = store.read_operation_receipt(key, max_state_bytes=max_state_bytes)
        if old is not None and old.fingerprint != fingerprint:
            raise ValueError("source purge receipt changed")
        key = "source-graph-" + sha256(json.dumps(parameters).encode()).hexdigest()
        fingerprint = store._fingerprint(key, "source_graph_reconciliation", None, {"purge_digest": digest_hex})
        result = store._write(None, _update, receipt, owner.execute(read_members, parameters),
                            digest_hex, max_state_bytes, operation_id=key, fingerprint=fingerprint,
                            max_state_bytes=max_state_bytes)
        return result, receipt[-1]


def main():
    from durable_recall import SQLiteRecall
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "database", "tenant", "project", "generation"):
        parser.add_argument(name)
    parser.add_argument("max_state_bytes", type=int)
    parser.add_argument("purge_id")
    parser.add_argument("--graph-job", action="store_true")
    args = parser.parse_args()
    try:
        scope = Scope(args.tenant, args.project)
        store = SQLiteRecall(args.database, scope, args.generation)
        result, at = _reconcile(store, scope, args.policy, args.purge_id, args.max_state_bytes)
    except (GraphUnavailable, OSError, ValueError, sqlite3.Error):
        print('{"error":"source_reconciliation_unavailable"}')
        return 1
    response = asdict(result)
    if args.graph_job:
        response["purge_committed_at"] = at
    print(json.dumps(response, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
