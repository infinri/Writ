//! Cross-language lifecycle and graph tests against the version-one durable authority.
#![cfg(feature = "sqlite-authority")]
#![allow(clippy::expect_used)]

use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use writ_neo4j::{
    Admission, AuthorityReadPort, AuthorityView, Budget, Edge, GraphError, Limits, Neo4jGraphPort,
    QueryApi, ReadAuthorization, ReadRequest, Relation, Scope, SqliteAuthority,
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
        let status = Command::new("python3")
            .arg("-B")
            .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/authority_state.py"))
            .arg(&self.path)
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
    for operation in ["invalid-cleanup", "invalid-content", "invalid-edge"] {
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
            .publish(export.clone(), None)
            .await
            .expect("durable publication");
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
        store.write("replace");
        assert!(matches!(
            graph
                .read(&Session, &store.reader(), "test-session", &request)
                .await,
            Err(GraphError::Unavailable)
        ));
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
