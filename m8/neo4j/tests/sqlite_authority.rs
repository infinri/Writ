//! Cross-language lifecycle and graph tests against the version-one durable authority.
#![cfg(feature = "sqlite-authority")]
#![allow(clippy::expect_used)]

use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use writ_neo4j::{
    Admission, AuthorityReadPort, AuthorityView, Budget, Edge, GraphError, Limits, Neo4jGraphPort,
    QueryApi, ReadAuthorization, ReadRequest, Relation, Scope, SqliteAuthority,
    SqliteAuthorityWriter,
};

struct Store {
    path: PathBuf,
    scope: Scope,
    nodes: usize,
}
impl Store {
    fn new() -> Self {
        Self::with_nodes(3)
    }
    fn with_nodes(nodes: usize) -> Self {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let project = format!("p-{}-{now}", std::process::id());
        let directory = std::env::temp_dir().join(format!("writ-m8-sqlite-{project}"));
        std::fs::create_dir(&directory).expect("exclusive test directory");
        let store = Self {
            nodes,
            path: directory.join("recall.sqlite"),
            scope: Scope {
                tenant: "benchmark".into(),
                project,
            },
        };
        store.write("seed");
        store
    }
    fn write(&self, operation: &str) {
        self.write_at(&self.path, operation)
    }
    fn write_at(&self, path: &Path, operation: &str) {
        let status = Command::new("python3")
            .arg("-B")
            .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/authority_state.py"))
            .arg(path)
            .arg(&self.scope.project)
            .arg(operation)
            .arg(self.nodes.to_string())
            .status()
            .expect("Python SQLite writer");
        assert!(status.success());
    }
    fn reader(&self) -> SqliteAuthority {
        SqliteAuthority::new(
            &self.path,
            self.scope.clone(),
            "restart-store".into(),
            self.nodes * 2048 + 65536,
        )
        .expect("authority")
    }
}
impl Drop for Store {
    fn drop(&mut self) {
        if let Some(dir) = self.path.parent() {
            let _ = std::fs::remove_dir_all(dir);
        }
    }
}
fn first_edge() -> Edge {
    Edge {
        origin: "memory-0".into(),
        origin_revision: 1,
        target: "memory-1".into(),
        target_revision: 1,
        relation: Relation::RelatedTo,
        source_id: "fixture".into(),
        evidence_sha256: format!("sha256:{}", "a".repeat(64)),
        observed_at: 1,
    }
}

#[test]
fn durable_writer_matches_python_consent_transition_and_replays_across_revisions() {
    let store = Store::new();
    store.write("replace");
    let alternate = store.path.with_extension("comparison");
    std::fs::copy(&store.path, &alternate).expect("quiescent comparison ledger");
    let writer = SqliteAuthorityWriter::new(
        &alternate,
        store.scope.clone(),
        "restart-store".into(),
        131072,
    )
    .expect("writer");
    let reader = SqliteAuthority::new(
        &alternate,
        store.scope.clone(),
        "restart-store".into(),
        131072,
    )
    .expect("reader");
    let operation = || writer.revoke_consent(2, "consent-memory-1", 7, "end-consent");
    let receipt = std::thread::scope(|s| {
        let competing = s.spawn(operation);
        let first = operation().expect("committed receipt");
        assert_eq!(competing.join().expect("joined"), Ok(first.clone()));
        first
    });
    store.write("revoke");
    assert_eq!(
        reader.restore_checkpoint().expect("Rust state and journal"),
        store
            .reader()
            .restore_checkpoint()
            .expect("reference state and journal")
    );
    assert_eq!(receipt.binding.revision, 3);
    assert!(reader
        .read_view(&store.scope, 6)
        .expect("before")
        .visible_memory("memory-1")
        .expect("visibility")
        .is_some());
    assert!(reader
        .read_view(&store.scope, 7)
        .expect("after")
        .visible_memory("memory-1")
        .expect("visibility")
        .is_none());
    assert!(writer
        .revoke_consent(2, "consent-memory-1", 8, "end-consent")
        .is_err());
    assert!(writer
        .revoke_consent(2, "consent-memory-2", 8, "stale")
        .is_err());
    assert!(writer
        .revoke_consent(3, "consent-memory-2", 0, "too-early")
        .is_err());
    assert!(writer.revoke_consent(3, "absent", 7, "unknown").is_err());
    assert_eq!(
        reader.restore_checkpoint().expect("unchanged"),
        store.reader().restore_checkpoint().expect("reference")
    );
    // The operation insert follows the state update. A real constraint failure
    // must roll both back before the next transaction can see a revocation.
    rusqlite::Connection::open(&alternate)
        .expect("disposable store")
        .execute_batch(
            "CREATE UNIQUE INDEX fixture_receipt_conflict ON recall_operation ((1))
                        WHERE id IN ('initial-import','blocked')",
        )
        .expect("rollback fixture");
    assert!(writer
        .revoke_consent(3, "consent-memory-2", 8, "blocked")
        .is_err());
    assert_eq!(
        reader.restore_checkpoint().expect("rollback"),
        store.reader().restore_checkpoint().expect("reference")
    );
    assert_eq!(
        writer
            .revoke_consent(3, "consent-memory-1", 7, "same-time")
            .expect("journal-only")
            .binding
            .revision,
        3
    );
    assert_eq!(
        writer
            .revoke_consent(3, "consent-memory-2", 8, "next")
            .expect("new revision")
            .binding
            .revision,
        4
    );
    assert_eq!(
        reader
            .read_operation_receipt("end-consent")
            .expect("read-only discovery"),
        Some(receipt.clone())
    );
    assert_eq!(
        reader
            .read_operation_receipt("blocked")
            .expect("rolled back"),
        None
    );
    assert_eq!(operation(), Ok(receipt));
}

#[test]
fn lifecycle_writer_matches_exact_reference_import_cleanup_and_tombstones() {
    let reference = Store::new();
    let path = reference.path.with_extension("other");
    reference.write_at(&path, "empty-batch");
    let initial = std::fs::read_to_string(path.with_extension("batch")).expect("initial batch");
    let writer = SqliteAuthorityWriter::new(
        &path,
        reference.scope.clone(),
        "restart-store".into(),
        131072,
    )
    .expect("writer");
    let reader = SqliteAuthority::new(
        &path,
        reference.scope.clone(),
        "restart-store".into(),
        131072,
    )
    .expect("reader");
    let compare = || {
        assert_eq!(
            reader.restore_checkpoint().expect("Rust state and journal"),
            reference
                .reader()
                .restore_checkpoint()
                .expect("Python reference")
        )
    };
    writer
        .reconcile(0, &initial, "initial-import")
        .expect("first import");
    compare();

    let mut corrupt: serde_json::Value = serde_json::from_str(&initial).expect("batch");
    corrupt["memories"][0]["text"] = serde_json::json!("different");
    // Reject inconsistent content even on replay of an existing fingerprint.
    assert!(writer
        .reconcile(0, &corrupt.to_string(), "initial-import")
        .is_err());
    let mut invalid_edges: serde_json::Value = serde_json::from_str(&initial).expect("batch");
    invalid_edges["edges"][0]["target_revision"] = serde_json::json!(99);
    assert!(writer
        .reconcile(1, &invalid_edges.to_string(), "invalid-edge")
        .is_err());
    let before = writer.preview_deletion("memory-1").expect("preview");
    reference.write_at(&path, "replacement-batch");
    let replacement =
        std::fs::read_to_string(path.with_extension("batch")).expect("replacement batch");
    writer
        .reconcile(1, &replacement, "new-revision")
        .expect("Unicode content");
    reference.write("replace");
    compare();

    assert!(writer.apply_cleanup(&before, "stale").is_err());
    writer
        .revoke_consent(2, "consent-memory-1", 7, "end-consent")
        .expect("revocation");
    reference.write("revoke");
    compare();
    let retention = writer.preview_retention(6).expect("impact");
    let mut forged = serde_json::to_value(&retention).expect("plan");
    forged["report"]["removed_edges"] = serde_json::json!(91);
    assert!(writer
        .apply_cleanup(
            &serde_json::from_value(forged).expect("shape"),
            "wrong-impact"
        )
        .is_err());
    writer
        .apply_cleanup(&retention, "sweep")
        .expect("retention");
    reference.write("retain");
    compare();
    assert!(writer.preview_retention(5).is_err());
    let deletion = writer.preview_deletion("memory-1").expect("delete plan");
    let receipt = writer.apply_cleanup(&deletion, "delete").expect("delete");
    reference.write("delete");
    compare();
    assert_eq!(writer.apply_cleanup(&deletion, "delete"), Ok(receipt));
    assert!(writer.reconcile(5, &initial, "reimport-deleted").is_err());
    compare();
    assert!(reader
        .read_view(&reference.scope, 3)
        .expect("after delete")
        .visible_memory("memory-1")
        .expect("visible memory")
        .is_none());
}

#[test]
fn reopened_authority_observes_exact_revision_consent_and_cleanup() {
    assert_eq!(rusqlite::version(), "3.54.1");
    let store = Store::new();
    let reader = store.reader();
    let old = reader.read_view(&store.scope, 5).expect("original view");
    let edge = first_edge();
    assert!(old.contains_visible_edge(&edge).expect("original evidence"));
    assert!(!old
        .contains_visible_edge(&Edge {
            source_id: "other".into(),
            ..edge.clone()
        })
        .expect("wrong evidence"));
    store.write("replace");
    assert!(old.contains_visible_edge(&edge).expect("pinned view"));
    let current = store.reader().read_view(&store.scope, 5).expect("reopened");
    assert_eq!(current.binding().revision, 2);
    let head = current
        .visible_memory("memory-0")
        .expect("read")
        .expect("replacement");
    assert_eq!(head.value, "Second observation λ");
    assert_eq!(
        (
            head.head.revision,
            head.head.visible_from,
            head.head.visible_until
        ),
        (2, 4, 6)
    );
    assert!(!current
        .contains_visible_edge(&edge)
        .expect("superseded edge"));
    reader
        .with_read_view(&store.scope, 5, |view| {
            assert_eq!(view.binding(), current.binding());
            assert_eq!(
                view.visible_memory("memory-0")?.expect("replacement").value,
                head.value
            );
            assert!(!view.contains_visible_edge(&edge)?);
            Ok(())
        })
        .expect("read within verified transaction");
    store.write("revoke");
    let before = reader
        .read_view(&store.scope, 6)
        .expect("before revocation");
    assert_eq!(
        before
            .visible_memory("memory-1")
            .expect("read")
            .expect("visible")
            .head
            .visible_until,
        7
    );
    let revoked = reader
        .read_view(&store.scope, 7)
        .expect("revocation effective");
    assert!(revoked.visible_memory("memory-1").expect("read").is_none());
    store.write("retain");
    let swept = store
        .reader()
        .read_view(&store.scope, 5)
        .expect("after retention");
    assert!(swept
        .visible_memory("memory-0")
        .expect("expired newest head")
        .is_none());
    store.write("delete");
    let deleted = store
        .reader()
        .read_view(&store.scope, 5)
        .expect("after deletion");
    assert_eq!(deleted.binding().revision, 5);
    assert!(deleted
        .visible_memory("memory-1")
        .expect("deleted")
        .is_none());
    assert!(deleted
        .visible_memory("memory-2")
        .expect("sibling")
        .is_some());
}

#[test]
fn fails_closed_for_wrong_scope_generation_size_and_state_digest() {
    let store = Store::new();
    let reader = store.reader();
    let other = Scope {
        tenant: "other".into(),
        project: store.scope.project.clone(),
    };
    assert!(matches!(
        reader.read_view(&other, 3),
        Err(GraphError::Contract)
    ));
    for (id, limit) in [("wrong-store", 65536), ("restart-store", 1)] {
        let reader = SqliteAuthority::new(&store.path, store.scope.clone(), id.into(), limit)
            .expect("reader");
        assert!(matches!(
            reader.read_view(&store.scope, 3),
            Err(GraphError::Unavailable)
        ));
    }
    let db = rusqlite::Connection::open(&store.path).expect("disposable db");
    db.execute("UPDATE recall_state SET revision=revision+1", [])
        .expect("inconsistent checkpoint");
    assert!(matches!(
        reader.read_view(&store.scope, 3),
        Err(GraphError::Unavailable)
    ));
}

#[test]
fn state_and_ordered_receipts_match_the_existing_authority() {
    let store = Store::new();
    store.write("checkpoint");
    let reader = store.reader();
    let before = reader.restore_checkpoint().expect("checkpoint");
    let expected: [String; 3] = serde_json::from_slice(
        &std::fs::read(store.path.with_extension("json")).expect("reference checkpoint"),
    )
    .expect("reference");
    assert_eq!(
        (&before.state_sha256, &before.operations_sha256),
        (&expected[0], &expected[1])
    );
    store.write("receipt-only");
    let after = store
        .reader()
        .restore_checkpoint()
        .expect("reopened checkpoint");
    assert_eq!(before.binding, after.binding);
    assert_eq!(before.state_sha256, after.state_sha256);
    assert_ne!(before.operations_sha256, after.operations_sha256);
    let limits = Limits { nodes: 3, edges: 2 };
    assert!(matches!(
        reader.restore_projection_snapshot(&before, 3, limits),
        Err(GraphError::Unavailable)
    ));
    let early = reader
        .read_view(&store.scope, 0)
        .expect("before visibility");
    assert!(early.visible_memory("memory-0").expect("memory").is_none());
    assert!(!early.contains_visible_edge(&first_edge()).expect("edge"));
    let snapshot = reader
        .restore_projection_snapshot(&after, 0, limits)
        .expect("future interval retained");
    assert_eq!((snapshot.nodes.len(), snapshot.edges.len()), (3, 2));
    assert!(matches!(
        early.projection_snapshot(Limits { nodes: 2, edges: 2 }),
        Err(GraphError::Unavailable)
    ));
    let db = rusqlite::Connection::open(&store.path).expect("disposable database");
    db.execute("UPDATE recall_operation SET committed_revision=2", [])
        .expect("inconsistent journal fixture");
    assert!(matches!(
        reader.restore_checkpoint(),
        Err(GraphError::Unavailable)
    ));
}

#[test]
fn consistent_outer_digest_cannot_substitute_for_valid_authority_facts() {
    for operation in ["note-valid-tombstone", "note-valid-successor"] {
        let store = Store::new();
        store.write(operation);
        store
            .reader()
            .read_view(&store.scope, 3)
            .expect("valid session note image");
    }
    for operation in [
        "invalid-cleanup",
        "invalid-content",
        "invalid-edge",
        "note-invalid-tombstone",
        "note-invalid-extension",
    ] {
        let store = Store::new();
        let reader = store.reader();
        reader
            .read_view(&store.scope, 3)
            .expect("prime exact scope image");
        store.write(operation);
        assert!(matches!(
            reader.read_view(&store.scope, 3),
            Err(GraphError::Unavailable)
        ));
        assert!(matches!(
            reader.restore_checkpoint(),
            Err(GraphError::Unavailable)
        ));
    }
}

#[test]
fn large_warm_read_checks_unvisited_bytes_and_does_not_release_stale_text() {
    fn detached_is_send_and_sync<T: Send + Sync>() {}
    detached_is_send_and_sync::<writ_neo4j::SqliteAuthorityView>();
    let store = Store::with_nodes(256);
    let reader = store.reader();
    let read_first = || {
        reader.with_read_view(&store.scope, 3, |view| {
            Ok(view
                .visible_memory("memory-0")?
                .expect("first memory")
                .value)
        })
    };
    assert_eq!(
        read_first().expect("cold read"),
        "Synthetic Recall observation for memory-0"
    );
    assert_eq!(
        read_first().expect("warm read"),
        "Synthetic Recall observation for memory-0"
    );
    let db = rusqlite::Connection::open(&store.path).expect("disposable authority");
    let bytes: i64 = db
        .query_one("SELECT octet_length(state) FROM recall_state", [], |r| {
            r.get(0)
        })
        .expect("length");
    assert!(bytes > 2 * 65536);
    assert_eq!(db.execute("UPDATE recall_state SET state=replace(state,'observation for memory-255','observation for memory-256')
                       WHERE instr(state,'observation for memory-255')>0", []).expect("alter unvisited content"),1);
    assert_eq!(read_first(), Err(GraphError::Unavailable));
    assert_eq!(reader.restore_checkpoint(), Err(GraphError::Unavailable));
}

#[test]
fn warm_utf16_store_preserves_the_utf8_authority_commitment() {
    let store = Store::with_nodes(256);
    let original = rusqlite::Connection::open(&store.path).expect("disposable authority");
    let schema: String = original
        .query_one(
            "SELECT sql FROM sqlite_schema WHERE name='recall_state'",
            [],
            |row| row.get(0),
        )
        .expect("schema");
    let (revision, raw, digest): (i64, String, String) = original
        .query_one(
            "SELECT revision,state,state_sha256 FROM recall_state",
            [],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .expect("source row");
    let path = store.path.with_extension("utf16");
    let mirror = rusqlite::Connection::open(&path).expect("alternate encoding");
    mirror
        .pragma_update(None, "encoding", "UTF-16le")
        .expect("UTF-16");
    mirror.execute_batch(&schema).expect("v1 schema");
    mirror
        .execute(
            "INSERT INTO recall_state VALUES (1,1,?1,?2,'restart-store',?3,?4,?5)",
            rusqlite::params![
                store.scope.tenant,
                store.scope.project,
                revision,
                raw,
                digest
            ],
        )
        .expect("transcoded state");
    let reader = SqliteAuthority::new(
        &path,
        store.scope.clone(),
        "restart-store".into(),
        1_048_576,
    )
    .expect("reader");
    for _ in 0..2 {
        reader
            .with_read_view(&store.scope, 3, |view| {
                assert_eq!(
                    view.visible_memory("memory-255")?
                        .expect("last visible head")
                        .value,
                    "Synthetic Recall observation for memory-255"
                );
                Ok(())
            })
            .expect("cold and warm UTF-8 commitment");
    }
}

#[test]
fn unchanged_revision_requires_current_bytes_and_current_visibility() {
    let store = Store::new();
    store.write("replace");
    let reader = store.reader();
    let old = reader
        .read_view(&store.scope, 5)
        .expect("visible replacement");
    assert_eq!(
        old.visible_memory("memory-0")
            .expect("read")
            .expect("head")
            .value,
        "Second observation λ"
    );
    let early = reader
        .read_view(&store.scope, 3)
        .expect("same image, earlier time");
    assert!(early.visible_memory("memory-0").expect("read").is_none());
    let late = reader
        .read_view(&store.scope, 6)
        .expect("same image, expired");
    assert!(late.visible_memory("memory-0").expect("read").is_none());
    let projection = late
        .projection_snapshot(Limits { nodes: 2, edges: 1 })
        .expect("time-filtered export");
    assert_eq!(projection.nodes.len(), 2);
    assert_eq!(projection.edges.len(), 1);
    store.write("reformat");
    let reformatted = reader
        .read_view(&store.scope, 5)
        .expect("changed byte offsets");
    assert_eq!(reformatted.binding(), old.binding());
    assert_eq!(
        reformatted
            .visible_memory("memory-0")
            .expect("read")
            .expect("head")
            .value,
        "Second observation λ"
    );
    let db = rusqlite::Connection::open(&store.path).expect("disposable database");
    db.execute("UPDATE recall_state SET state=state || ' '", [])
        .expect("uncertified bytes");
    assert!(matches!(
        reader.read_view(&store.scope, 5),
        Err(GraphError::Unavailable)
    ));
    assert!(matches!(
        reader.restore_checkpoint(),
        Err(GraphError::Unavailable)
    ));
    assert_eq!(
        old.visible_memory("memory-0")
            .expect("previously pinned")
            .expect("head")
            .value,
        "Second observation λ"
    );
}

#[test]
fn concurrent_readers_keep_old_views_and_observe_new_generation_of_heads() {
    let store = Store::new();
    let reader = store.reader();
    let ready = std::sync::mpsc::channel();
    std::thread::scope(|threads| {
        let mut releases = Vec::new();
        for _ in 0..4 {
            let (release, resume) = std::sync::mpsc::channel();
            releases.push(release);
            let ready = ready.0.clone();
            let reader = &reader;
            let scope = &store.scope;
            threads.spawn(move || {
                let old = reader.read_view(scope, 5).expect("old view");
                ready.send(()).expect("old read ready");
                resume
                    .recv_timeout(Duration::from_secs(10))
                    .expect("writer committed");
                let new = reader.read_view(scope, 5).expect("new view");
                assert_eq!((old.binding().revision, new.binding().revision), (1, 2));
                assert!(old.contains_visible_edge(&first_edge()).expect("old edge"));
                assert!(!new
                    .contains_visible_edge(&first_edge())
                    .expect("superseded edge"));
                assert_eq!(
                    new.visible_memory("memory-0")
                        .expect("read")
                        .expect("head")
                        .value,
                    "Second observation λ"
                );
                assert_eq!(
                    old.visible_memory("memory-0")
                        .expect("read")
                        .expect("head")
                        .value,
                    "Synthetic Recall observation for memory-0"
                );
            });
        }
        drop(ready.0);
        for _ in &releases {
            ready
                .1
                .recv_timeout(Duration::from_secs(10))
                .expect("workers pinned old views");
        }
        store.write("replace");
        for release in releases {
            release.send(()).expect("resume worker");
        }
    });
}

struct Session;
impl ReadAuthorization for Session {
    fn admit(&self, id: &str, scope: &Scope) -> Result<Option<Admission>, GraphError> {
        Ok((id == "test-session").then(|| Admission {
            session_id: id.into(),
            scope: scope.clone(),
            revision: 1,
            observed_at: 3,
        }))
    }
    fn confirm(&self, admission: &Admission) -> Result<bool, GraphError> {
        Ok(admission.session_id == "test-session")
    }
}

fn graph_port(limits: Limits) -> Neo4jGraphPort {
    let port = std::env::var("WRIT_M8_NEO4J_PORT").expect("port");
    let password = std::fs::read_to_string(
        std::env::var_os("WRIT_M8_NEO4J_PASSWORD_FILE").expect("password path"),
    )
    .expect("password");
    let query = QueryApi::loopback(
        format!("127.0.0.1:{port}").parse().expect("address"),
        "neo4j",
        password.trim_end(),
        Duration::from_secs(30),
    )
    .expect("client");
    Neo4jGraphPort::new(query, limits).expect("port")
}

#[test]
#[ignore = "requires the authenticated disposable Neo4j instance"]
fn neo4j_read_uses_a_fresh_sqlite_authority_after_restart() {
    let store = Store::new();
    store.write("checkpoint");
    let graph = graph_port(Limits { nodes: 3, edges: 2 });
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("runtime");
    runtime.block_on(async {
        graph.initialize_schema().await.expect("schema");
        let authority = store.reader();
        let pinned = authority.restore_checkpoint().expect("staged authority");
        let export = authority
            .restore_projection_snapshot(&pinned, 3, Limits { nodes: 3, edges: 2 })
            .expect("transactional export");
        let checkpoint = graph
            .publish_authority_revision(&authority, &pinned.binding, 3, None)
            .await
            .expect("durable publication");
        assert_eq!(
            graph
                .publish_authority_revision(&authority, &pinned.binding, 3, None)
                .await,
            Ok(checkpoint.clone())
        );
        let expected: [String; 3] = serde_json::from_slice(
            &std::fs::read(store.path.with_extension("json")).expect("reference checkpoint"),
        )
        .expect("reference");
        assert_eq!(checkpoint.digest, expected[2]);
        graph
            .verify_restore_with_authority(&checkpoint, export)
            .await
            .expect("paired candidates");
        let request = ReadRequest {
            scope: &store.scope,
            origin: "memory-0",
            budget: Budget {
                depth: 2,
                nodes: 3,
                edges: 2,
            },
        };
        let outcome = graph
            .read(&Session, &store.reader(), "test-session", &request)
            .await
            .expect("verified read");
        assert_eq!(outcome.memories.len(), 3);
        assert_eq!(
            outcome.memories[1].value,
            "Synthetic Recall observation for memory-1"
        );
        assert_eq!(outcome.edges[0], first_edge());
        store.write("replacement-batch");
        let writer = SqliteAuthorityWriter::new(
            &store.path,
            store.scope.clone(),
            "restart-store".into(),
            131072,
        )
        .expect("writer");
        writer
            .reconcile(
                1,
                &std::fs::read_to_string(store.path.with_extension("batch")).expect("batch"),
                "new-revision",
            )
            .expect("commit successor authority");
        assert!(matches!(
            graph
                .read(&Session, &store.reader(), "test-session", &request)
                .await,
            Err(GraphError::Unavailable)
        ));
        assert_eq!(
            graph
                .publish_authority_revision(&authority, &pinned.binding, 3, None)
                .await,
            Err(GraphError::Unavailable)
        );
        graph
            .verify_restore_candidate(&checkpoint)
            .await
            .expect("old graph remains fenced");
        let next = authority
            .restore_checkpoint()
            .expect("new authority revision");
        let advanced = graph
            .publish_authority_revision(&authority, &next.binding, 5, Some(&checkpoint))
            .await
            .expect("successor publication");
        assert_eq!(advanced.binding.revision, 2);
        assert_eq!(
            graph
                .publish_authority_revision(&authority, &next.binding, 5, Some(&checkpoint))
                .await,
            Ok(advanced.clone())
        );
        graph
            .verify_restore_candidate(&advanced)
            .await
            .expect("exact replay");
    });
}

#[test]
#[ignore = "requires the authenticated disposable Neo4j instance and measurement settings"]
fn measure_durable_authority_chain() {
    let setting = |key: &str| {
        std::env::var(key)
            .expect("measurement setting")
            .parse::<usize>()
            .expect("count")
    };
    let nodes = setting("WRIT_M8_MEASURE_NODES");
    let samples = setting("WRIT_M8_MEASURE_SAMPLES");
    let workers = setting("WRIT_M8_MEASURE_WORKERS");
    assert!((8..=10_000).contains(&nodes));
    assert!((1..=32).contains(&workers));
    assert!((1..=10_000).contains(&samples));
    let store = Store::with_nodes(nodes);
    let authority = store.reader();
    let limits = Limits {
        nodes,
        edges: nodes,
    };
    let runtime = || {
        tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .expect("runtime")
    };
    let checkpoint = runtime().block_on(async {
        let graph = graph_port(limits);
        graph.initialize_schema().await.expect("schema");
        let snapshot = authority
            .read_view(&store.scope, 3)
            .expect("pinned authority")
            .projection_snapshot(limits)
            .expect("export");
        graph.publish(snapshot, None).await.expect("publish")
    });
    let scope = &store.scope;
    let read = |graph: &Neo4jGraphPort, executor: &tokio::runtime::Runtime, index: usize| {
        let origin = format!("memory-{index}");
        let request = ReadRequest {
            scope,
            origin: &origin,
            budget: Budget {
                depth: 4,
                nodes: 5,
                edges: 4,
            },
        };
        let start = Instant::now();
        let result = executor
            .block_on(graph.read(&Session, &authority, "test-session", &request))
            .expect("verified walk");
        let elapsed = start.elapsed();
        assert_eq!(result.checkpoint, checkpoint);
        assert_eq!(result.edges.len(), 4);
        assert!(!result.truncated);
        assert_eq!(result.memories.len(), 5);
        for (offset, memory) in result.memories.iter().enumerate() {
            assert_eq!(
                memory.value,
                format!("Synthetic Recall observation for memory-{}", index + offset)
            );
        }
        elapsed
    };
    let mut clients = Vec::with_capacity(workers);
    for worker in 0..workers {
        let executor = runtime();
        let graph = graph_port(limits);
        for i in 0..3 {
            read(
                &graph,
                &executor,
                ((i * workers + worker) * 17) % (nodes - 4),
            );
        }
        clients.push((executor, graph));
    }
    let started = Instant::now();
    let mut durations = std::thread::scope(|threads| {
        let mut handles = Vec::new();
        for (worker, (executor, graph)) in clients.into_iter().enumerate() {
            handles.push(threads.spawn(move || {
                (0..samples)
                    .map(|i| {
                        read(
                            &graph,
                            &executor,
                            ((i * workers + worker) * 17) % (nodes - 4),
                        )
                    })
                    .collect::<Vec<_>>()
            }));
        }
        let mut durations = Vec::with_capacity(samples * workers);
        for handle in handles {
            durations.extend(handle.join().expect("worker"));
        }
        durations
    });
    let elapsed = started.elapsed();
    durations.sort_unstable();
    let p95 = durations[(durations.len() * 95).div_ceil(100) - 1];
    println!("durable_sqlite_nodes={nodes} workers={workers} samples={} p95_ms={:.3} reads_per_second={:.3} sqlite_bytes={}",durations.len(),p95.as_secs_f64()*1000.,durations.len() as f64/elapsed.as_secs_f64(),std::fs::metadata(&store.path).expect("database").len());
}

#[test]
fn visibility_refusal_at_commit_rolls_back_head_and_receipt_and_archive_fences_edges() {
    use writ_neo4j::VisibilityRequest;
    let store = Store::new();
    let writer = SqliteAuthorityWriter::new(
        &store.path,
        store.scope.clone(),
        "restart-store".into(),
        65536,
    )
    .expect("configured writer");
    let digest = format!("sha256:{}", "a".repeat(64));
    let archive = VisibilityRequest {
        memory_id: "memory-0",
        expected_revision: 1,
        head_revision: 1,
        evidence_sha256: &digest,
        archived: true,
    };
    let calls = std::cell::Cell::new(0);
    let expire = || {
        calls.set(calls.get() + 1);
        Ok(if calls.get() == 1 { 3 } else { 20 })
    };
    let baseline = store.reader().restore_checkpoint().expect("initial");
    assert_eq!(
        writer.set_visibility(&archive, "steward", "archive", &expire),
        Err(GraphError::Unauthorized)
    );
    assert_eq!(
        store.reader().restore_checkpoint().expect("rolled back"),
        baseline
    );
    assert!(store
        .reader()
        .read_operation_receipt("archive")
        .expect("lookup")
        .is_none());
    assert_eq!(
        writer
            .set_visibility(&archive, "steward", "archive", &|| Ok(3))
            .expect("archived")
            .binding
            .revision,
        2
    );
    let view = store.reader().read_view(&store.scope, 3).expect("current");
    assert!(view.visible_memory("memory-0").expect("head").is_none());
    assert!(!view.contains_visible_edge(&first_edge()).expect("edge"));
    // A second writer changing unrelated authority data must preserve archived state.
    store.write("revoke-after-archive");
    assert!(store
        .reader()
        .read_view(&store.scope, 3)
        .expect("after Python writer")
        .visible_memory("memory-0")
        .expect("head")
        .is_none());
}

#[test]
fn removal_hides_immediately_preserves_unrelated_receipts_and_purges_after_grace() {
    use writ_neo4j::{RemovalRequest, RemovalStep};
    let store = Store::new();
    let writer = SqliteAuthorityWriter::new(
        &store.path,
        store.scope.clone(),
        "restart-store".into(),
        65536,
    )
    .expect("writer");
    let evidence = format!("sha256:{}", "a".repeat(64));
    let request = |step, expected_revision| RemovalRequest {
        step,
        expected_revision,
        memory_id: "memory-0",
        head_revision: 1,
        evidence_sha256: &evidence,
    };
    let before = store
        .reader()
        .read_operation_receipt("initial-import")
        .expect("initial receipt");
    let apply = |step, revision, key, at| {
        writer.remove_memory(&request(step, revision), "steward", key, &|| Ok(at))
    };
    let scheduled = apply(RemovalStep::Schedule, 1, "schedule", 3).expect("soft deletion");
    assert_eq!(scheduled.binding.revision, 2);
    let view = store
        .reader()
        .read_view(&store.scope, 3)
        .expect("new authority");
    assert!(view.visible_memory("memory-0").expect("head").is_none());
    assert!(!view.contains_visible_edge(&first_edge()).expect("edge"));
    assert!(writer.preview_visibility("memory-0", true, 3).is_err());
    let cleanup = writer
        .preview_deletion("memory-0")
        .expect("private cleanup preview");
    assert!(writer.apply_cleanup(&cleanup, "early-cleanup").is_err());
    assert!(apply(RemovalStep::Finalize, 2, "early", 4).is_err());
    assert!(apply(RemovalStep::Undo, 2, "expired-undo", 20).is_err());
    store.write("revoke-after-archive");
    let due = 3 + 7 * 86400;
    let preview = writer
        .preview_removal("memory-0", RemovalStep::Finalize, due)
        .expect("deletion preview");
    assert_eq!(preview["incident_edges"], 1);
    assert_eq!(preview["expected_revision"], 3);
    assert_eq!(
        apply(RemovalStep::Finalize, 2, "finish", due),
        Err(GraphError::RevisionConflict)
    );
    let completed = apply(RemovalStep::Finalize, 3, "finish", due).expect("finalized");
    assert_eq!(completed.binding.revision, 4);
    assert_eq!(
        apply(RemovalStep::Finalize, 3, "finish", due + 1).expect("reply recovery"),
        completed
    );
    assert_eq!(
        store
            .reader()
            .read_operation_receipt("initial-import")
            .expect("preserved receipt"),
        before
    );
    let db = rusqlite::Connection::open(&store.path).expect("inspection");
    let raw: String = db
        .query_row("SELECT state FROM recall_state", [], |r| r.get(0))
        .expect("state");
    let image: serde_json::Value = serde_json::from_str(&raw).expect("image");
    assert!(image["lifecycle_records"]
        .as_array()
        .expect("rows")
        .iter()
        .all(|m| m["consent"]["memory_id"] != "memory-0"));
    assert!(image["edges"]
        .as_array()
        .expect("edges")
        .iter()
        .all(|edge| edge["origin"] != "memory-0" && edge["target"] != "memory-0"));
    assert_eq!(image["deleted"][0], "memory-0");
    assert_eq!(image["removal_history"][1]["operation_id"], "finish");
    assert_eq!(image["removal_history"][1]["evidence_sha256"], evidence);
}

#[test]
fn admitted_successor_withdrawal_and_expiry_prevent_stale_correction() {
    use writ_neo4j::{CorrectionRequest, HeadBinding};
    let store = Store::new();
    // The existing Python producer supplies the exact renewed consent and text.
    store.write("replacement-batch");
    let batch: serde_json::Value = serde_json::from_slice(
        &std::fs::read(store.path.with_extension("batch")).expect("successor batch"),
    )
    .expect("valid batch");
    let candidate = batch["memories"][0].to_string();
    let request = CorrectionRequest {
        memory_id: "memory-0",
        admission_id: "reviewed-renewal",
        candidate: &candidate,
    };
    let writer = SqliteAuthorityWriter::new(
        &store.path,
        store.scope.clone(),
        "restart-store".into(),
        65536,
    )
    .expect("writer");
    let admission = writer
        .admit_correction(1, &request, 5)
        .expect("independent admission");
    assert_eq!(admission.binding.revision, 1);
    let before = store
        .reader()
        .restore_checkpoint()
        .expect("after admission");
    let digest = format!("sha256:{}", "a".repeat(64));
    let binding = HeadBinding {
        expected_revision: 1,
        head_revision: 1,
        evidence_sha256: &digest,
    };
    let checks = std::cell::Cell::new(0);
    let expires_before_commit = || {
        checks.set(checks.get() + 1);
        Ok(if checks.get() == 1 { 5 } else { 6 })
    };
    assert_eq!(
        writer.correct_memory(
            &request,
            &binding,
            "steward",
            "apply",
            &expires_before_commit
        ),
        Err(GraphError::Unauthorized)
    );
    assert_eq!(
        store.reader().restore_checkpoint().expect("rollback"),
        before
    );
    assert!(writer.preview_correction(&request, 6).is_err());
    writer
        .withdraw_correction(1, &request, "withdraw-before-use", 5)
        .expect("withdraw staged consent");
    assert!(writer.preview_correction(&request, 5).is_err());
    let later = HeadBinding {
        expected_revision: 2,
        ..binding
    };
    assert!(writer
        .correct_memory(&request, &later, "steward", "apply", &|| Ok(5))
        .is_err());
    assert!(store
        .reader()
        .read_operation_receipt("apply")
        .expect("receipts")
        .is_none());
    // Even the prior import route refuses this withdrawn consent id.
    assert!(writer
        .reconcile(2, &batch.to_string(), "old-ingestion")
        .is_err());
}
