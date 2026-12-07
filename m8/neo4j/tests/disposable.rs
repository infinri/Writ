//! Authenticated tests and timings on the disposable Neo4j instance.
#![allow(clippy::expect_used)]

use std::cell::Cell;
use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use writ_neo4j::{
    Admission, AuthorityReadPort, AuthorityView, Binding, Budget, Checkpoint, Edge, GraphError,
    Limits, Memory, Neo4jGraphPort, Node, QueryApi, ReadAuthorization, ReadRequest, Relation,
    Scope, Snapshot,
};

const AT: i64 = 5;
const BUDGET: Budget = Budget {
    depth: 4,
    nodes: 5,
    edges: 4,
};

struct Session {
    at: i64,
    confirm: Cell<bool>,
}

impl ReadAuthorization for Session {
    fn admit(&self, session_id: &str, scope: &Scope) -> Result<Option<Admission>, GraphError> {
        Ok((session_id == "session").then(|| Admission {
            session_id: session_id.into(),
            scope: scope.clone(),
            revision: 1,
            observed_at: self.at,
        }))
    }

    fn confirm(&self, _: &Admission) -> Result<bool, GraphError> {
        Ok(self.confirm.get())
    }
}

struct Authority {
    binding: Binding,
    nodes: HashMap<String, Node>,
    edges: HashSet<Edge>,
    reads: AtomicUsize,
}

impl From<&Snapshot> for Authority {
    fn from(snapshot: &Snapshot) -> Self {
        Self {
            binding: snapshot.binding.clone(),
            nodes: snapshot
                .nodes
                .iter()
                .map(|node| (node.memory_id.clone(), node.clone()))
                .collect(),
            edges: snapshot.edges.iter().cloned().collect(),
            reads: AtomicUsize::new(0),
        }
    }
}

struct View<'a> {
    authority: &'a Authority,
    at: i64,
}

impl AuthorityView for View<'_> {
    type Payload = String;

    fn binding(&self) -> &Binding {
        &self.authority.binding
    }

    fn observed_at(&self) -> i64 {
        self.at
    }

    fn visible_memory(&self, memory_id: &str) -> Result<Option<Memory<String>>, GraphError> {
        Ok(self
            .authority
            .nodes
            .get(memory_id)
            .filter(|head| head.visible_from <= self.at && self.at < head.visible_until)
            .map(|head| Memory {
                scope: self.binding().scope.clone(),
                head: head.clone(),
                value: format!("authority-only {memory_id}"),
            }))
    }

    fn contains_visible_edge(&self, edge: &Edge) -> Result<bool, GraphError> {
        Ok(self.authority.edges.contains(edge)
            && edge.observed_at <= self.at
            && self
                .visible_memory(&edge.origin)?
                .is_some_and(|memory| memory.head.revision == edge.origin_revision)
            && self
                .visible_memory(&edge.target)?
                .is_some_and(|memory| memory.head.revision == edge.target_revision))
    }
}

impl AuthorityReadPort for Authority {
    type View<'a> = View<'a>;

    fn read_view(&self, scope: &Scope, at: i64) -> Result<View<'_>, GraphError> {
        assert_eq!(scope, &self.binding.scope);
        self.reads.fetch_add(1, Ordering::Relaxed);
        Ok(View {
            authority: self,
            at,
        })
    }
}

fn fixture(size: usize) -> Snapshot {
    let unique = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("clock")
        .as_nanos();
    let nodes: Vec<_> = (0..size)
        .map(|i| Node {
            memory_id: format!("memory-{i:06}"),
            revision: 1,
            visible_from: 3,
            visible_until: 100,
        })
        .collect();
    let edges = nodes
        .windows(2)
        .map(|pair| Edge {
            origin: pair[0].memory_id.clone(),
            origin_revision: 1,
            target: pair[1].memory_id.clone(),
            target_revision: 1,
            relation: Relation::Supports,
            source_id: "synthetic".into(),
            evidence_sha256: format!("sha256:{}", "a".repeat(64)),
            observed_at: 3,
        })
        .collect();
    Snapshot {
        binding: Binding {
            scope: Scope {
                tenant: "rust-conventional".into(),
                project: format!("p-{unique}"),
            },
            store_id: "synthetic-store".into(),
            revision: 1,
        },
        observed_at: 3,
        nodes,
        edges,
    }
}

fn port() -> Neo4jGraphPort {
    let port = std::env::var("WRIT_M8_NEO4J_PORT").expect("disposable Neo4j port");
    let password_file = std::env::var_os("WRIT_M8_NEO4J_PASSWORD_FILE").expect("password file");
    let password = std::fs::read_to_string(password_file).expect("disposable password");
    let query = QueryApi::loopback(
        format!("127.0.0.1:{port}").parse().expect("loopback port"),
        "neo4j",
        password.trim_end_matches(['\n', '\r']),
        Duration::from_secs(30),
    )
    .expect("Query API");
    Neo4jGraphPort::new(
        query,
        Limits {
            nodes: 10_000,
            edges: 40_000,
        },
    )
    .expect("GraphPort")
}

fn runtime() -> tokio::runtime::Runtime {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("runtime")
}

#[test]
#[ignore = "requires the authenticated disposable Neo4j instance"]
fn persistent_graph_replay_revocation_and_restore() {
    runtime().block_on(async {
        let graph = port();
        graph.initialize_schema().await.expect("schema");
        let snapshot = fixture(8);
        let checkpoint = graph
            .publish(snapshot.clone(), None)
            .await
            .expect("initial graph");
        assert_eq!(
            graph
                .publish(snapshot.clone(), None)
                .await
                .expect("exact replay"),
            checkpoint
        );
        let reopened = port();
        reopened
            .verify_restore_candidate(&checkpoint)
            .await
            .expect("retained topology");
        reopened
            .verify_restore_with_authority(&checkpoint, snapshot.clone())
            .await
            .expect("matched authority and projection");
        let mut incomplete = snapshot.clone();
        incomplete.edges.pop();
        assert_eq!(
            reopened
                .verify_restore_with_authority(&checkpoint, incomplete)
                .await,
            Err(GraphError::Unavailable)
        );
        let scope = &snapshot.binding.scope;
        let session = Session {
            at: AT,
            confirm: Cell::new(true),
        };
        let mut authority = Authority::from(&snapshot);
        let read = ReadRequest {
            scope,
            origin: "memory-000000",
            budget: BUDGET,
        };
        let outcome = reopened
            .read(&session, &authority, "session", &read)
            .await
            .expect("walk");
        assert_eq!(outcome.memories.len(), 5);
        assert_eq!(outcome.memories[0].value, "authority-only memory-000000");
        assert_eq!(outcome.edges.len(), 4);
        assert!(!outcome.truncated);
        assert_eq!(authority.reads.load(Ordering::Relaxed), 1);
        let outcome = reopened
            .read(&session, &authority, "unadmitted", &read)
            .await;
        assert!(matches!(outcome, Err(GraphError::Unauthorized)));
        assert_eq!(authority.reads.load(Ordering::Relaxed), 1);
        session.confirm.set(false);
        let outcome = reopened.read(&session, &authority, "session", &read).await;
        assert!(matches!(outcome, Err(GraphError::Unauthorized)));
        session.confirm.set(true);

        // An authority revision change hides the old projection immediately.
        authority.binding.revision = 2;
        authority.nodes.remove("memory-000000");
        let outcome = reopened.read(&session, &authority, "session", &read).await;
        assert!(matches!(outcome, Err(GraphError::Unavailable)));
        let mut revised = snapshot.clone();
        revised.binding.revision = 2;
        revised.nodes.remove(0);
        revised.edges.remove(0);
        let revised_checkpoint = graph
            .publish(revised, Some(&checkpoint))
            .await
            .expect("revocation");
        assert!(matches!(
            graph.verify_restore_candidate(&checkpoint).await,
            Err(GraphError::Unavailable)
        ));
        assert!(matches!(
            graph.publish(snapshot.clone(), None).await,
            Err(GraphError::Unavailable)
        ));
        let outcome = reopened
            .read(&session, &authority, "session", &read)
            .await
            .expect("missing origin");
        assert!(outcome.memories.is_empty());
        assert_eq!(outcome.checkpoint, revised_checkpoint);

        let mut alternate = snapshot;
        alternate.binding.scope.tenant = "other-tenant".into();
        let alternate_checkpoint = graph
            .publish(alternate, None)
            .await
            .expect("independent tenant");
        graph
            .verify_restore_candidate(&alternate_checkpoint)
            .await
            .expect("isolated tenant");
        graph
            .verify_restore_candidate(&revised_checkpoint)
            .await
            .expect("original tenant");
        let mut empty = fixture(0);
        empty.binding = revised_checkpoint.binding.clone();
        empty.binding.revision += 1;
        let empty_checkpoint = graph
            .publish(empty.clone(), Some(&revised_checkpoint))
            .await
            .expect("empty scoped replacement");
        assert_eq!(
            graph
                .publish(empty, None)
                .await
                .expect("empty exact replay"),
            empty_checkpoint
        );
        graph
            .verify_restore_candidate(&alternate_checkpoint)
            .await
            .expect("empty replacement left second tenant untouched");
    });
}

#[test]
#[ignore = "requires the authenticated disposable Neo4j instance"]
fn bounded_and_concurrent_publication() {
    runtime().block_on(async {
        let graph = port();
        graph.initialize_schema().await.expect("schema");
        let snapshot = fixture(8);
        let checkpoint = graph
            .publish(snapshot.clone(), None)
            .await
            .expect("initial graph");
        let session = Session {
            at: AT,
            confirm: Cell::new(true),
        };
        let mut authority = Authority::from(&snapshot);
        let read = ReadRequest {
            scope: &snapshot.binding.scope,
            origin: "memory-000000",
            budget: Budget {
                depth: 4,
                nodes: 2,
                edges: 2,
            },
        };
        let outcome = graph
            .read(&session, &authority, "session", &read)
            .await
            .expect("bounded walk");
        assert_eq!(outcome.memories.len(), 2);
        assert_eq!(outcome.edges.len(), 1);
        assert!(outcome.truncated);
        authority.edges.remove(&snapshot.edges[1]);
        assert!(matches!(
            graph.read(&session, &authority, "session", &read).await,
            Err(GraphError::Contract)
        ));

        let mut next = snapshot.clone();
        next.binding.revision = 2;
        let mut competing = next.clone();
        competing.observed_at = 4;
        let left = port();
        let right = port();
        let a = tokio::spawn({
            let checkpoint = checkpoint.clone();
            async move { left.publish(next, Some(&checkpoint)).await }
        });
        let b = tokio::spawn(async move { right.publish(competing, Some(&checkpoint)).await });
        let a = a.await.expect("first task");
        let b = b.await.expect("second task");
        let committed = match (a, b) {
            (Ok(committed), Err(GraphError::Unavailable))
            | (Err(GraphError::Unavailable), Ok(committed)) => committed,
            other => unreachable!("one committed and one stale publication: {other:?}"),
        };
        graph
            .verify_restore_candidate(&committed)
            .await
            .expect("winning checkpoint");
    });
}

async fn measure_lookup(
    graph: &Neo4jGraphPort,
    session: &Session,
    authority: &Authority,
    snapshot: &Snapshot,
    checkpoint: &Checkpoint,
    index: usize,
) -> Duration {
    let read = ReadRequest {
        scope: &snapshot.binding.scope,
        origin: &snapshot.nodes[index].memory_id,
        budget: BUDGET,
    };
    let start = Instant::now();
    let walk = graph
        .read(session, authority, "session", &read)
        .await
        .expect("chain walk");
    let elapsed = start.elapsed();
    assert_eq!(walk.memories.len(), 5);
    for (memory, expected) in walk.memories.iter().zip(&snapshot.nodes[index..]) {
        assert_eq!(&memory.head, expected);
    }
    assert_eq!(&walk.edges, &snapshot.edges[index..index + 4]);
    assert_eq!(&walk.checkpoint, checkpoint);
    assert!(!walk.truncated);
    elapsed
}

#[test]
#[ignore = "requires the authenticated disposable Neo4j instance"]
fn measure_chain() {
    runtime().block_on(async {
        let size = std::env::var("WRIT_M8_MEASURE_NODES").expect("node count").parse::<usize>().expect("nodes");
        assert!((8..=10_000).contains(&size));
        let samples = std::env::var("WRIT_M8_MEASURE_SAMPLES").expect("sample count").parse::<usize>().expect("samples");
        assert!(samples > 0);
        let graph = port();
        graph.initialize_schema().await.expect("schema");
        let snapshot = fixture(size);
        let authority = Authority::from(&snapshot);
        let session = Session { at: AT, confirm: Cell::new(true) };
        let setup_start = Instant::now();
        let checkpoint = graph.publish(snapshot.clone(), None).await.expect("setup");
        let setup = setup_start.elapsed();
        let replay_start = Instant::now();
        graph.publish(snapshot.clone(), None).await.expect("replay");
        let replay = replay_start.elapsed();
        let mut durations = Vec::with_capacity(samples);
        for i in 0..samples + 10 {
            let index = (i * 17) % (size - 4);
            let elapsed = measure_lookup(&graph, &session, &authority, &snapshot, &checkpoint, index).await;
            if i >= 10 {
                durations.push(elapsed);
            }
        }
        let total: Duration = durations.iter().sum();
        durations.sort_unstable();
        let p50 = durations[samples.div_ceil(2) - 1];
        let p95 = durations[(samples * 95).div_ceil(100) - 1];
        let mut next = snapshot;
        next.binding.revision += 1;
        let rebuild_start = Instant::now();
        graph.publish(next, Some(&checkpoint)).await.expect("rebuild");
        let rebuild = rebuild_start.elapsed();
        println!("nodes={size} samples={samples} setup_ms={:.3} replay_ms={:.3} rebuild_ms={:.3} p50_ms={:.3} p95_ms={:.3} lookups_per_sec={:.3}",
            setup.as_secs_f64() * 1000.0, replay.as_secs_f64() * 1000.0,
            rebuild.as_secs_f64() * 1000.0, p50.as_secs_f64() * 1000.0, p95.as_secs_f64() * 1000.0,
            samples as f64 / total.as_secs_f64());
    });
}

#[test]
#[ignore = "requires the authenticated disposable Neo4j instance"]
fn measure_concurrent_chain() {
    let setting = |name| {
        std::env::var(name)
            .expect("measurement setting")
            .parse::<usize>()
            .expect("count")
    };
    let size = setting("WRIT_M8_MEASURE_NODES");
    let samples = setting("WRIT_M8_MEASURE_SAMPLES");
    let workers = setting("WRIT_M8_MEASURE_WORKERS");
    assert!((8..=10_000).contains(&size));
    assert!(samples > 0);
    assert!((2..=32).contains(&workers));

    let snapshot = fixture(size);
    let authority = Authority::from(&snapshot);
    let checkpoint = runtime().block_on(async {
        let graph = port();
        graph.initialize_schema().await.expect("schema");
        graph.publish(snapshot.clone(), None).await.expect("setup")
    });

    // Warm each worker's own runtime and connection before the timed workload.
    let mut clients = Vec::with_capacity(workers);
    for worker in 0..workers {
        let executor = runtime();
        let graph = port();
        let session = Session {
            at: AT,
            confirm: Cell::new(true),
        };
        executor.block_on(async {
            for i in 0..10 {
                let index = ((i * workers + worker) * 17) % (size - 4);
                measure_lookup(&graph, &session, &authority, &snapshot, &checkpoint, index).await;
            }
        });
        clients.push((executor, graph, session));
    }

    let started = Instant::now();
    let authority = &authority;
    let snapshot = &snapshot;
    let checkpoint = &checkpoint;
    let mut durations = std::thread::scope(|scope| {
        let mut threads = Vec::with_capacity(workers);
        for (worker, (executor, graph, session)) in clients.into_iter().enumerate() {
            threads.push(scope.spawn(move || {
                executor.block_on(async {
                    let mut durations = Vec::with_capacity(samples);
                    for i in 0..samples {
                        let index = ((i * workers + worker) * 17) % (size - 4);
                        durations.push(
                            measure_lookup(
                                &graph, &session, authority, snapshot, checkpoint, index,
                            )
                            .await,
                        );
                    }
                    durations
                })
            }));
        }
        let mut durations = Vec::with_capacity(samples * workers);
        for thread in threads {
            durations.extend(thread.join().expect("lookup worker"));
        }
        durations
    });
    let elapsed = started.elapsed();
    durations.sort_unstable();
    let p95 = durations[(durations.len() * 95).div_ceil(100) - 1];
    println!(
        "nodes={size} workers={workers} samples={} p95_ms={:.3} lookups_per_sec={:.3}",
        durations.len(),
        p95.as_secs_f64() * 1000.0,
        durations.len() as f64 / elapsed.as_secs_f64()
    );
}

#[test]
#[ignore = "requires three phases with a stopped and restarted disposable Neo4j"]
fn server_restart_phase() {
    let phase = std::env::var("WRIT_M8_RESTART_PHASE").expect("restart phase");
    let checkpoint_file = std::env::var_os("WRIT_M8_RESTART_CHECKPOINT").expect("checkpoint file");
    let mut snapshot = fixture(8);
    snapshot.binding.scope.project = std::env::var("WRIT_M8_RESTART_SCOPE").expect("restart scope");
    runtime().block_on(async {
        let graph = port();
        let at = snapshot.observed_at;
        let scope = snapshot.binding.scope.clone();
        match phase.as_str() {
            "publish" => {
                graph.initialize_schema().await.expect("schema");
                let checkpoint = graph.publish(snapshot, None).await.expect("initial write");
                std::fs::write(checkpoint_file, &checkpoint.digest).expect("checkpoint digest");
            }
            "stopped" => {
                assert!(matches!(
                    graph.retained_checkpoint(&scope, at).await,
                    Err(GraphError::Unavailable)
                ));
            }
            "reopened" => {
                let expected = Checkpoint {
                    binding: snapshot.binding.clone(),
                    observed_at: at,
                    digest: std::fs::read_to_string(checkpoint_file).expect("checkpoint digest"),
                };
                graph
                    .verify_restore_candidate(&expected)
                    .await
                    .expect("retained after restart");
                let authority = Authority::from(&snapshot);
                let session = Session {
                    at: AT,
                    confirm: Cell::new(true),
                };
                let read = ReadRequest {
                    scope: &scope,
                    origin: "memory-000000",
                    budget: BUDGET,
                };
                let outcome = graph
                    .read(&session, &authority, "session", &read)
                    .await
                    .expect("walk after restart");
                assert_eq!(outcome.memories.len(), 5);
                assert_eq!(outcome.edges.len(), 4);
                assert_eq!(outcome.checkpoint, expected);
            }
            _ => unreachable!("unexpected restart phase"),
        }
    });
}

#[test]
#[ignore = "requires a disposable HTTPS Neo4j with a test root and localhost certificate"]
fn tls_requires_correct_server_name() {
    let port = std::env::var("WRIT_M8_NEO4J_HTTPS_PORT").expect("HTTPS port");
    let password_file = std::env::var_os("WRIT_M8_NEO4J_PASSWORD_FILE").expect("password file");
    let password = std::fs::read_to_string(password_file).expect("disposable password");
    let der_file = std::env::var_os("WRIT_M8_NEO4J_ROOT_DER").expect("test root DER");
    let mut roots = writ_neo4j::RootCertStore::empty();
    roots
        .add(std::fs::read(der_file).expect("test root bytes").into())
        .expect("test trust anchor");
    let graph = |authority: String| {
        let query = QueryApi::tls(
            &authority,
            roots.clone(),
            "neo4j",
            password.trim_end_matches(['\n', '\r']),
            Duration::from_secs(30),
        )
        .expect("TLS client");
        Neo4jGraphPort::new(
            query,
            Limits {
                nodes: 100,
                edges: 100,
            },
        )
        .expect("GraphPort")
    };
    runtime().block_on(async {
        let good = graph(format!("localhost:{port}"));
        good.initialize_schema().await.expect("authenticated HTTPS");
        let snapshot = fixture(8);
        let initial = good
            .publish(snapshot, None)
            .await
            .expect("HTTPS publication");
        good.verify_restore_candidate(&initial)
            .await
            .expect("HTTPS readback");
        let wrong = graph(format!("127.0.0.1:{port}"));
        assert!(matches!(
            wrong.retained_checkpoint(&initial.binding.scope, AT).await,
            Err(GraphError::Unavailable)
        ));
    });
}
