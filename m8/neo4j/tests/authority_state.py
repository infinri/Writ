"""Write disposable version-one Recall stores using the existing SQLite authority."""

from dataclasses import asdict, replace
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmark_graph import workload
from durable_recall import SQLiteRecall, _state_digest
from neo4j_graph import _snapshot_digest, _snapshot_rows
from projection_fixture import ViewBinding
from recall_fixture import GraphUnavailable

path, project, action, size = sys.argv[1:]
scope, names, memories, edges = workload(int(size), project)
store_id = "restart-store"
store = SQLiteRecall(Path(path), scope, store_id)
if action == "seed":
    store = SQLiteRecall.create(Path(path), scope, store_id)
    store.reconcile(0, memories, edges, operation_id="initial-import")
elif action == "empty-batch":
    SQLiteRecall.create(Path(path), scope, store_id)
    Path(path).with_suffix(".batch").write_text(json.dumps({
        "memories": [asdict(m) for m in memories], "edges": [asdict(e) for e in edges],
    }))
elif action in ("replace", "replacement-batch"):
    text = "Second observation λ"
    consent = replace(memories[0].consent, content_sha256=sha256(text.encode()).hexdigest(),
                      revision=2, consent_id="replacement-consent", granted_at=4, confidence_basis_points=8750)
    replacement = replace(memories[0], text=text, consent=consent, retained_until=6)
    if action == "replace":
        store.reconcile(1, [replacement], operation_id="new-revision")
    else:
        Path(path).with_suffix(".batch").write_text(json.dumps({"memories": [asdict(replacement)], "edges": []}))
elif action == "revoke-after-archive":
    store.revoke(2, memories[1].consent.consent_id, 7, operation_id="revoke-neighbor")
elif action == "revoke":
    store.revoke(2, memories[1].consent.consent_id, 7, operation_id="end-consent")
elif action == "retain":
    store.apply_cleanup(store.preview_retention(6), operation_id="sweep")
elif action == "delete":
    store.apply_cleanup(store.preview_deletion(names[1]), operation_id="delete")
elif action == "checkpoint":
    checkpoint = store.restore_checkpoint()
    projection = store.restore_projection_snapshot(checkpoint, 3, max_nodes=3, max_edges=2)
    Path(path).with_suffix(".json").write_text(json.dumps([
        checkpoint.state_sha256, checkpoint.operations_sha256,
        _snapshot_digest(_snapshot_rows(projection, 3, 2)),
    ]))
elif action == "receipt-only":
    store.reconcile(1, memories, edges, operation_id="exact-replay")
elif action == "reformat":
    with sqlite3.connect(path) as sql:
        revision, raw = sql.execute("SELECT revision,state FROM recall_state").fetchone()
        raw = json.dumps(json.loads(raw), sort_keys=False, indent=2, ensure_ascii=False)
        sql.execute("UPDATE recall_state SET state=?,state_sha256=?",
                    (raw, _state_digest(ViewBinding(scope, store_id, revision), raw)))
elif action.startswith("note-"):
    with sqlite3.connect(path) as sql:
        revision, raw = sql.execute("SELECT revision,state FROM recall_state").fetchone()
        state = json.loads(raw)
        first = state.pop("memories")[0]
        state["edges"] = []
        source = json.dumps({"kind": "session_note", "session_id": "active", "note": "private",
                             "evidence": ["sha256:" + "b" * 64]})
        fingerprint = sha256(source.encode()).hexdigest()
        consent = first["consent"]
        consent.update(record_kind="session_note", knowledge_class="claim", content_sha256=fingerprint,
                       granted_at=1, expires_at=8)
        consent["evidence"].update(evidence_sha256="sha256:" + fingerprint, observed_at=1)
        state["capture_history"] = [{"memory_id": consent["memory_id"], "kind": "session_note",
                                    "evidence": "sha256:" + fingerprint, "actor": "steward", "at": 1,
                                    "admission_id": "consent", "operation_id": "note", "committed_revision": 1}]
        state["capture_records"] = []
        state["expired"] = [[consent, 6]]
        state["purged_through"] = 6
        if action == "note-invalid-tombstone":
            consent["expires_at"] = 5
        if action in ("note-invalid-extension", "note-valid-successor"):
            successor = {**consent, "revision": 2, "consent_id": "next"}
            state["capture_records"].append({"text": source, "retained_until": 7, "consent": successor})
            state["purged_through"] = 0
            state["expired"] = []
            state["capture_records"].insert(0, {"text": source, "retained_until": 6, "consent": consent})
            state["capture_records"][1]["retained_until"] = 6 if action == "note-valid-successor" else 7
        raw = json.dumps(state, sort_keys=True, separators=(",", ":"))
        sql.execute("UPDATE recall_state SET state=?,state_sha256=?",
                    (raw, _state_digest(ViewBinding(scope, store_id, revision), raw)))
    try:
        store.read_view(scope, 3)
    except GraphUnavailable:
        assert action.startswith("note-invalid")
    else:
        assert action.startswith("note-valid")
elif action in ("invalid-cleanup", "invalid-content", "invalid-edge"):
    with sqlite3.connect(path) as sql:
        revision, raw = sql.execute("SELECT revision,state FROM recall_state").fetchone()
        state = json.loads(raw)
        if action == "invalid-cleanup":
            state["receipts"] = [{"plan": {"scope": {"tenant": "other", "project": project},
                "store_id": store_id, "revision": 0, "memory_id": names[1]}, "committed_revision": 1}]
        elif action == "invalid-content":
            state["memories"][0]["text"] = "Different observation"
        else:
            state["edges"][0]["target_revision"] = 7
        raw = json.dumps(state, sort_keys=True, separators=(",", ":"))
        sql.execute("UPDATE recall_state SET state=?,state_sha256=?",
                    (raw, _state_digest(ViewBinding(scope, store_id, revision), raw)))
    try:
        store.read_view(scope, 3)
    except GraphUnavailable:
        pass
    else:
        raise AssertionError("Python authority accepted inconsistent fixture")
else:
    raise ValueError("unknown state operation")
