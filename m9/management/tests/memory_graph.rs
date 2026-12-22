#![allow(clippy::unwrap_used)]

mod common;
use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use writ_kernel::json::Digest;
use writ_neo4j::{Limits, Neo4jGraphPort, QueryApi, Scope, SqliteAuthority, SqliteAuthorityWriter};
use writ_policy_management_lab::{identity::CATALOG_SCHEMA, Store};

#[test]
#[ignore = "requires a disposable authenticated loopback Neo4j with both HTTP and trusted TLS"]
fn scoped_management_walk_uses_current_authority_and_bounded_topology() {
    let port: u16 = std::env::var("WRIT_M8_NEO4J_PORT")
        .unwrap()
        .parse()
        .unwrap();
    let address: std::net::SocketAddr = std::env::var("WRIT_RECALL_NEO4J_AUTHORITY")
        .unwrap()
        .parse()
        .unwrap();
    assert!(address.ip().is_loopback());
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let project = format!("p{nonce}");
    let scope = Scope {
        tenant: "tenant".into(),
        project: project.clone(),
    };
    let root = std::env::temp_dir().join(format!("writ-test-graph-{nonce}"));
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
    std::fs::DirBuilder::new()
        .mode(0o700)
        .create(&root)
        .unwrap();
    let modules = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../m8")
        .canonicalize()
        .unwrap();
    let database = root.join("recall");
    let python = Command::new("python3")
        .args(["-c", "import sys; print(sys.executable)"])
        .output()
        .unwrap();
    let python = PathBuf::from(String::from_utf8(python.stdout).unwrap().trim());
    assert!(Command::new(&python).args(["-I","-B","-c",r#"
import sys
sys.path.insert(0,sys.argv[1])
from hashlib import sha256
from pathlib import Path
from dataclasses import replace
from durable_recall import SQLiteRecall
from recall_fixture import Consent, Edge, Memory, Provenance, Scope
scope = Scope('tenant', sys.argv[3])
source = Provenance('source', 'sha256:' + sha256(b'source-runbook').hexdigest(), 1)
rows = []
for i in range(205):
    text = f'private fixture content {i}'
    consent = Consent(scope, f'consent-{i}', 'subject', f'm{i}', 1, source, sha256(text.encode()).hexdigest(), 1, 4102444800, 0 if i == 1 else None)
    rows.append(Memory(consent, text, 4102444800))
links = [(0,1),(1,2),(2,3)] + [(4,i) for i in range(5,205)]
edges = [Edge(scope, f'm{origin}', 1, f'm{target}', 1, 'supports', source) for origin,target in links]
SQLiteRecall.create(sys.argv[2], scope, 'generation').reconcile(0, rows, edges)
for label, other in [('tenant', Scope('neighbor',scope.project)), ('project', Scope(scope.tenant,scope.project+'-neighbor'))]:
    item = replace(rows[0], consent=replace(rows[0].consent, scope=other, memory_id='only-'+label))
    SQLiteRecall.create(Path(sys.argv[2]).with_name(label),other,'generation').reconcile(0,[item])
"#]).arg(&modules).arg(&database).arg(&project).status().unwrap().success());
    let identity = root.join("identity");
    let db = Connection::open(&identity).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    db.execute("INSERT INTO principals VALUES('alice','management',1)", [])
        .unwrap();
    let token = b"12345678901234567890123456789012";
    db.execute(
        "INSERT INTO credentials VALUES(?,'alice',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();
    let credential = root.join("credential");
    common::credential(&credential, token).unwrap();
    let management = root.join("management");
    Store::create(&management).unwrap();

    let password =
        std::fs::read_to_string(std::env::var_os("WRIT_M8_NEO4J_PASSWORD_FILE").unwrap()).unwrap();
    let graph_password = root.join("graph-password");
    common::credential(&graph_password, password.trim_end().as_bytes()).unwrap();
    let query = QueryApi::loopback(
        ([127, 0, 0, 1], port).into(),
        "neo4j",
        password.trim_end(),
        Duration::from_secs(30),
    )
    .unwrap();
    let graph = Neo4jGraphPort::new(
        query,
        Limits {
            nodes: 205,
            edges: 203,
        },
    )
    .unwrap();
    let authorities = [
        (database.clone(), scope.clone()),
        (
            root.join("tenant"),
            Scope {
                tenant: "neighbor".into(),
                project: project.clone(),
            },
        ),
        (
            root.join("project"),
            Scope {
                tenant: "tenant".into(),
                project: format!("{project}-neighbor"),
            },
        ),
    ];
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    runtime.block_on(async {
        graph.initialize_schema().await.unwrap();
        for (path, database_scope) in &authorities {
            let authority =
                SqliteAuthority::new(path, database_scope.clone(), "generation".into(), 1048576)
                    .unwrap();
            let binding = authority.restore_checkpoint().unwrap().binding;
            graph
                .publish_authority_revision(&authority, &binding, 1, None)
                .await
                .unwrap();
        }
    });

    let raw = |scope_project: &str, origin: &str, extra: Value, html: bool| {
        let mut request = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":scope_project},
                      "operation":"memory.graph","memory_id":origin});
        request
            .as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        if request["operation"] == "memory.list" || request["operation"] == "control.search" {
            request.as_object_mut().unwrap().remove("memory_id");
        }
        let program = env!("CARGO_BIN_EXE_writ-manage-local");
        let mut command = if html
            && request["operation"] == "memory.graph"
            && std::env::var_os("WRIT_TEST_SCREEN_DIR").is_some()
        {
            let mut c = Command::new(&python);
            c.args(["-I", "-B"])
                .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/paired_cli.py"))
                .arg("--screen")
                .arg(program);
            c
        } else {
            Command::new(program)
        };
        let mut child = command
            .arg(if request["operation"] == "control.search" {
                "search"
            } else {
                "memory"
            })
            .arg(&management)
            .arg(&credential)
            .args(html.then_some("--html"))
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
            .env("WRIT_RECALL_NEO4J_PASSWORD_FILE", &graph_password)
            .env("WRIT_RECALL_PYTHON", &python)
            .env("WRIT_RECALL_MODULES", &modules)
            .env("WRIT_RECALL_DB", &database)
            .env("WRIT_RECALL_TENANT", "tenant")
            .env("WRIT_RECALL_PROJECT", &project)
            .env("WRIT_RECALL_GENERATION", "generation")
            .env("WRIT_RECALL_MAX_STATE_BYTES", "1048576")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(request.to_string().as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let call = |scope_project: &str, origin: &str, extra: Value| {
        let output = raw(scope_project, origin, extra, false);
        assert!(!String::from_utf8_lossy(&output.stdout).contains("private fixture content"));
        let report: Value = serde_json::from_slice(&output.stdout).unwrap();
        assert_eq!(Some(output.status.success()), report["ok"].as_bool());
        report
    };

    assert_eq!(call(&project, "m0", json!({}))["ok"], false);
    db.execute(
        "INSERT INTO scoped_grants VALUES('alice','tenant',?,'viewer')",
        [&project],
    )
    .unwrap();
    // These foreign-only IDs exist in different authenticated SQLite stores
    // and in the same live Neo4j database as the selected scope.
    for foreign in ["only-tenant", "only-project"] {
        assert_eq!(
            call(&project, foreign, json!({})),
            call(&project, "absent", json!({}))
        );
        let hidden = call(&project, foreign, json!({"operation":"memory.inspect"}));
        let missing = call(&project, "absent", json!({"operation":"memory.inspect"}));
        assert_eq!(hidden["ok"], true);
        assert_eq!(hidden["result"]["binding"], missing["result"]["binding"]);
        assert!(hidden["result"]["memory"].is_null() && missing["result"]["memory"].is_null());
    }
    let discovered = call(
        &project,
        "",
        json!({"operation":"control.search","query":"m204"}),
    );
    assert_eq!(
        discovered["result"]["groups"]["memories"]["matches"],
        json!([{"memory_id":"m204"}]),
        "{discovered}"
    );
    let listing = call(&project, "", json!({"operation":"memory.list","limit":200}));
    assert_eq!(listing["ok"], true);
    assert!(
        !listing.to_string().contains("only-tenant")
            && !listing.to_string().contains("only-project")
    );
    for operation in ["memory.list", "memory.inspect", "memory.graph"] {
        let query = |tenant: &str, project: &str| {
            let mut extra =
                json!({"operation":operation,"scope":{"tenant":tenant,"project":project}});
            if operation == "memory.list" {
                extra["limit"] = json!(1);
            }
            call(project, "m0", extra)
        };
        let absent_scope = query("absent", "absent");
        assert_eq!(absent_scope["ok"], false);
        assert_eq!(query("neighbor", &project), absent_scope);
        assert_eq!(
            query("tenant", &format!("{project}-neighbor")),
            absent_scope
        );
    }
    std::fs::set_permissions(&graph_password, std::fs::Permissions::from_mode(0o640)).unwrap();
    assert_eq!(call(&project, "m0", json!({}))["ok"], false);
    std::fs::set_permissions(&graph_password, std::fs::Permissions::from_mode(0o400)).unwrap();
    let report = call(&project, "m0", json!({}));
    assert_eq!(report["ok"], true, "{report}");
    let html = raw(&project, "m0", json!({}), true);
    assert!(html.status.success());
    let html = String::from_utf8(html.stdout).unwrap();
    assert!(html.contains("supports <a href=\"#memory-1\">m1</a>"));
    assert!(html.contains("0.00%") && html.contains("Unreported"));
    assert!(!html.contains("private fixture content"));
    let result = &report["result"];
    let ids: Vec<_> = result["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .map(|node| node["memory_id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, ["m0", "m1", "m2"]);
    let heads = result["nodes"].as_array().unwrap();
    assert!(heads[0]["confidence"].is_null());
    assert_eq!(heads[1]["confidence"]["basis_points"], 0);
    assert_eq!(heads[1]["confidence"]["source"], heads[1]["provenance"]);
    assert_eq!(heads[1]["provenance"]["source_id"], "source");
    assert_eq!(heads[1]["provenance"]["observed_at"], 1);
    assert_eq!(heads[1]["consent"]["id"], "consent-1");
    assert_eq!(heads[1]["consent"]["status"], "active");
    assert_eq!(heads[1]["retained_until"], 4102444800_i64);
    assert_eq!(result["edges"].as_array().unwrap().len(), 2);
    assert_eq!(result["edges"][0]["source_id"], "source");
    assert_eq!(result["depth"], 2);
    assert_eq!(call("other", "m0", json!({}))["ok"], false);
    assert_eq!(call(&project, "m0", json!({"limit":201}))["ok"], false);
    let wide = call(&project, "m4", json!({}));
    assert_eq!(wide["result"]["nodes"].as_array().unwrap().len(), 200);
    assert_eq!(wide["result"]["truncated"], true);
    // Test the production consumer and projection from a committed-receipt input.
    let source_db = root.join("knowledge");
    let deletion = Connection::open(&source_db).unwrap();
    deletion
        .execute_batch(writ_local_management::knowledge::POLICY_SCHEMA)
        .unwrap();
    let evidence = Digest::of_bytes(b"source-runbook").to_string();
    let stages = root.join("stages");
    let knowledge = root.join("m7");
    for path in [&stages, &knowledge] {
        std::fs::DirBuilder::new().mode(0o700).create(path).unwrap();
    }
    let catalog = evidence_catalog::DurableCatalog::create(&knowledge, 4096).unwrap();
    let kscope = evidence_catalog::Scope {
        tenant: "tenant",
        project: &project,
    };
    let shared = Digest::of_bytes(b"referenced twice");
    let observation = |source: &str| evidence_catalog::Observation {
        source_ref: source.into(),
        observed_at_unix_secs: 1,
    };
    let (rev, generation) = catalog
        .record_and_refresh(
            0,
            kscope,
            None,
            vec![
                (b"source-runbook".to_vec(), observation("source")),
                (b"referenced twice".to_vec(), observation("source")),
                (b"referenced twice".to_vec(), observation("another-source")),
            ],
            &[&evidence, shared.as_str()],
        )
        .unwrap();
    let pin = catalog.snapshot().unwrap();
    deletion
        .execute(
            "INSERT INTO knowledge_publications VALUES('tenant',?,?,?,?,?)",
            rusqlite::params![
                project,
                Digest::of_bytes(b"policy").as_str(),
                rev as i64,
                pin.checkpoint_digest().as_str(),
                generation as i64
            ],
        )
        .unwrap();
    deletion
        .execute(
            "INSERT INTO knowledge_sources VALUES('tenant',?,'source',1,1)",
            [&project],
        )
        .unwrap();
    let lifecycle_at = |req: Value, html: bool, selected: &Path, paired: bool| {
        let program = env!("CARGO_BIN_EXE_writ-manage-local");
        let capture = std::env::var_os("WRIT_TEST_SCREEN_DIR").is_some()
            && (html || req["preview"] == true)
            && matches!(
                req["operation"].as_str(),
                Some(
                    "knowledge.source.delete_impact"
                        | "knowledge.source.deletion_audit"
                        | "knowledge.source.undo_delete"
                        | "knowledge.source.schedule_delete"
                )
            );
        let mut command = if paired || capture {
            let mut c = Command::new(&python);
            c.args(["-I", "-B"])
                .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/paired_cli.py"));
            if capture {
                c.arg("--screen");
            }
            c.arg(program);
            c
        } else {
            Command::new(program)
        };
        command.arg("curate").arg(&management).arg(&credential);
        if html {
            command.arg("--html");
        }
        for role in ["hold", "task", "approval", "stepup", "media", "archive"] {
            let prefix = format!("WRIT_SOURCE_{}", role.to_ascii_uppercase());
            command
                .env(format!("{prefix}_DB"), root.join(role))
                .env(format!("{prefix}_OWNER"), role)
                .env(format!("{prefix}_GENERATION"), "generation");
        }
        command
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
            .env("WRIT_KNOWLEDGE_POLICY", selected)
            .env("WRIT_KNOWLEDGE_CATALOG", &knowledge)
            .env("WRIT_KNOWLEDGE_STAGES", &stages)
            .env("WRIT_RECALL_NEO4J_PASSWORD_FILE", &graph_password)
            .env("WRIT_RECALL_DB", &database)
            .env("WRIT_RECALL_GENERATION", "generation")
            .env("WRIT_RECALL_TENANT", "tenant")
            .env("WRIT_RECALL_PROJECT", &project)
            .env("WRIT_RECALL_MAX_STATE_BYTES", "1048576")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped());
        let mut child = command.spawn().unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(req.to_string().as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let lifecycle = |req: Value, html: bool| lifecycle_at(req, html, &source_db, false);
    let impact = |html| {
        lifecycle(
            json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},
        "operation":"knowledge.source.delete_impact","source_ref":"source"}),
            html,
        )
    };
    assert!(!impact(false).status.success());
    db.execute(
        "INSERT INTO knowledge_curators VALUES('alice','tenant',?)",
        [&project],
    )
    .unwrap();
    let file = root.join("import.md");
    std::fs::write(&file, "a separate source").unwrap();
    let imported = Command::new(&python)
        .arg("-B")
        .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("../knowledge_import.py"))
        .arg(&file)
        .args([
            "--tenant",
            "tenant",
            "--project",
            &project,
            "--source",
            "unrelated",
            "--version",
            "v1",
            "--management",
            env!("CARGO_BIN_EXE_writ-manage-local"),
            "--management-db",
        ])
        .arg(&management)
        .arg("--credential")
        .arg(&credential)
        .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
        .env("WRIT_KNOWLEDGE_POLICY", &source_db)
        .env("WRIT_KNOWLEDGE_CATALOG", &knowledge)
        .env("WRIT_KNOWLEDGE_STAGES", &stages)
        .output()
        .unwrap();
    assert!(imported.status.success(), "{:?}", imported.stderr);
    let shown = impact(false);
    assert!(shown.status.success(), "{:?}", shown.stdout);
    let report: Value = serde_json::from_slice(&shown.stdout).unwrap();
    let counts = &report["result"];
    let candidates = counts["catalog_replacements"].as_array().unwrap();
    assert_eq!(candidates.len(), 2);
    assert!(candidates.iter().all(|c| c["original"] != c["replacement"]));
    for (key, value) in [
        ("chunks", 2),
        ("registered_catalogs", 2),
        ("chunk_copies", 4),
        ("shared_chunks", 1),
    ] {
        assert_eq!(counts[key], value, "{counts}");
    }
    for (key, value) in [
        ("graph_edges", 203),
        ("stored_edges", 203),
        ("graph_endpoints", 205),
        ("dependent_memories", 205),
        ("dependent_revisions", 205),
    ] {
        assert_eq!(counts["recall"][key], value, "{counts}");
    }
    let page = impact(true);
    assert!(page.status.success());
    let html = String::from_utf8(page.stdout).unwrap();
    assert!(
        html.contains("Knowledge source deletion impact")
            && html.contains("Affected projected relationships")
    );
    assert!(!html.contains("private fixture content"));
    assert_eq!(
        deletion
            .query_row("SELECT count(*) FROM knowledge_purge_receipts", [], |row| {
                row.get::<_, i64>(0)
            })
            .unwrap(),
        0
    );
    let schedule = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},
        "operation":"knowledge.source.schedule_delete","source_ref":"source","expected_deletion_revision":0,"preview":true,"idempotency_key":"delete-source"});
    assert!(!lifecycle(schedule.clone(), false).status.success());
    let mut owners = Vec::new();
    for role in ["hold", "task", "approval", "stepup", "media", "archive"] {
        let owner = Connection::open(root.join(role)).unwrap();
        owner
            .execute_batch(include_str!("../src/source_deletion_authority.sql"))
            .unwrap();
        owner
            .execute(
                "INSERT INTO source_authority VALUES(1,?,?, 'generation',1)",
                [role, role],
            )
            .unwrap();
        owner.execute("INSERT INTO source_eligibility VALUES('tenant',?,'legacy','source',1,?,?,?,0,0,4102444800)",
            rusqlite::params![project,Digest::of_bytes(b"policy").as_str(),pin.checkpoint_digest().as_str(),generation as i64]).unwrap();
        owners.push(owner);
    }
    // Retain a second clean policy store for an independently timed conventional
    // exercise spanning the grace period. Both use the same real catalog slots.
    let historic = root.join("historical-source.db");
    deletion
        .execute("VACUUM INTO ?", [historic.to_str().unwrap()])
        .unwrap();
    let preview = lifecycle(schedule.clone(), false);
    assert!(preview.status.success(), "{:?}", preview.stdout);
    let preview: Value = serde_json::from_slice(&preview.stdout).unwrap();
    let proof = Digest::of_bytes(b"conventional-verified-presentation");
    let mut commit = schedule.clone();
    commit["preview"] = json!(false);
    commit["statement"] = preview["result"]["statement"].clone();
    commit["confirmation"] = preview["result"]["confirmation"].clone();
    commit["proof_id"] = json!(proof.as_str());
    let issue = |at: i64, revoked: bool| {
        owners[3]
            .execute(
                "INSERT OR REPLACE INTO source_stepup VALUES(?,?,1,?,4102444800,?)",
                rusqlite::params![
                    proof.as_str(),
                    commit["statement"].as_str().unwrap(),
                    at,
                    revoked
                ],
            )
            .unwrap();
    };
    let now = i64::try_from(
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs(),
    )
    .unwrap();
    issue(now - 300, false);
    assert!(!lifecycle(commit.clone(), false).status.success());
    issue(now, true);
    assert!(!lifecycle(commit.clone(), false).status.success());
    issue(now, false);
    for owner in &owners[..3] {
        owner
            .execute("UPDATE source_eligibility SET blocked=1", [])
            .unwrap();
        assert!(!lifecycle(commit.clone(), false).status.success());
        owner
            .execute("UPDATE source_eligibility SET blocked=0", [])
            .unwrap();
    }
    owners[0]
        .execute("UPDATE source_authority SET head=2", [])
        .unwrap();
    assert!(!lifecycle(commit.clone(), false).status.success());
    owners[0]
        .execute("UPDATE source_eligibility SET head=2", [])
        .unwrap();
    assert!(!lifecycle(commit.clone(), false).status.success()); // prior review pins the old owner head
    let renewed = lifecycle(schedule, false);
    assert!(renewed.status.success());
    commit["statement"] =
        serde_json::from_slice::<Value>(&renewed.stdout).unwrap()["result"]["statement"].clone();
    owners[3]
        .execute(
            "UPDATE source_stepup SET statement=?",
            [commit["statement"].as_str().unwrap()],
        )
        .unwrap();
    let visible = || {
        deletion.query_row("SELECT count(*) FROM knowledge_served_windows WHERE tenant='tenant' AND project=? AND source_ref='source'",
        [&project],|r|r.get::<_,i64>(0)).unwrap()
    };
    assert_eq!(visible(), 1);
    let done = lifecycle_at(commit.clone(), false, &source_db, true);
    assert!(done.status.success(), "{:?}", done.stdout);
    assert_eq!(done.stdout, lifecycle(commit, false).stdout);
    assert_eq!(visible(), 0);
    let receipt: Value = serde_json::from_slice(&done.stdout).unwrap();
    assert_eq!(
        receipt["result"]["undo_until"].as_i64().unwrap()
            - receipt["result"]["happened"].as_i64().unwrap(),
        7 * 86400
    );
    let mut undo = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},
        "operation":"knowledge.source.undo_delete","source_ref":"source","expected_deletion_revision":1,"preview":true,"idempotency_key":"undo-source"});
    let up = lifecycle(undo.clone(), false);
    assert!(up.status.success());
    let up: Value = serde_json::from_slice(&up.stdout).unwrap();
    undo["preview"] = json!(false);
    undo["statement"] = up["result"]["statement"].clone();
    undo["confirmation"] = up["result"]["confirmation"].clone();
    assert!(lifecycle(undo, false).status.success());
    assert_eq!(visible(), 1);
    assert_eq!(
        deletion
            .query_row("SELECT count(*) FROM knowledge_deletion_events", [], |r| {
                r.get::<_, i64>(0)
            })
            .unwrap(),
        2
    );
    let evidence_read = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},
        "operation":"knowledge.source.deletion_audit","source":"source","source_kind":"legacy",
        "deletion_revision":1,"receipt_digest":receipt["result"]["receipt_digest"]});
    assert!(!lifecycle(evidence_read.clone(), false).status.success());
    db.execute(
        "INSERT INTO scoped_grants VALUES('alice','tenant',?,'security-auditor')",
        [&project],
    )
    .unwrap();
    let observed = lifecycle(evidence_read.clone(), true);
    assert!(observed.status.success(), "{:?}", observed.stdout);
    assert!(String::from_utf8(observed.stdout)
        .unwrap()
        .contains("Original source membership digest"));
    let mut altered = evidence_read;
    altered["receipt_digest"] = json!(Digest::of_bytes(b"incorrect retained proof").as_str());
    assert!(!lifecycle(altered, false).status.success());
    let uploaded: Value = serde_json::from_slice(&imported.stdout).unwrap();
    let staged = stages.join(uploaded["job"]["result"]["slot"].as_str().unwrap());
    let moved = root.join("unavailable-stage");
    std::fs::rename(&staged, &moved).unwrap();
    assert!(!impact(false).status.success());
    std::fs::rename(&moved, &staged).unwrap();
    // Each file fits the single-checkpoint limit. Their sum exceeds the
    // synchronous impact budget, which must refuse before decoding this file.
    let checkpoint = staged.join("catalog.checkpoint");
    let saved = root.join("saved-checkpoint");
    std::fs::rename(&checkpoint, &saved).unwrap();
    std::fs::File::create(&checkpoint)
        .unwrap()
        .set_len(64 * 1024 * 1024)
        .unwrap();
    let refused = impact(false);
    assert!(!refused.status.success());
    assert!(String::from_utf8(refused.stdout)
        .unwrap()
        .contains("LIMIT_EXCEEDED"));
    std::fs::rename(&saved, &checkpoint).unwrap();
    // The disposable source owner uses its controllable clock; the other
    // services and the final installed auditor still use their ordinary clocks.
    use writ_local_management::source_lifecycle::{ImpactGraph, LifecycleOwner};
    use writ_policy_management_lab::{identity::CatalogAuthority, RequestV1, Service};
    let historic_owner = LifecycleOwner {
        impact_graph: Some(ImpactGraph {
            scope: scope.clone(),
            db: SqliteAuthority::new(&database, scope.clone(), "generation".into(), 1048576)
                .unwrap(),
            graph: Neo4jGraphPort::new(
                QueryApi::loopback(
                    ([127, 0, 0, 1], port).into(),
                    "neo4j",
                    password.trim_end(),
                    Duration::from_secs(30),
                )
                .unwrap(),
                Limits {
                    nodes: 205,
                    edges: 203,
                },
            )
            .unwrap(),
        }),
        policy: historic.clone(),
        catalog: Some(knowledge.clone()),
        stages: Some(stages.clone()),
        source_time: |guard| {
            if !guard.still_valid() {
                return Err(writ_policy_management_lab::Error::Unauthorized);
            }
            Ok(1)
        },
    };
    for role in ["hold", "task", "approval", "stepup", "media", "archive"] {
        let prefix = format!("WRIT_SOURCE_{}", role.to_ascii_uppercase());
        std::env::set_var(format!("{prefix}_DB"), root.join(role));
        std::env::set_var(format!("{prefix}_OWNER"), role);
        std::env::set_var(format!("{prefix}_GENERATION"), "generation");
    }
    let store = Store::open_without_recovery(&management).unwrap();
    let auth = CatalogAuthority(identity.clone());
    let service = Service::new(&store, Some(&auth)).with_knowledge_lifecycle(&historic_owner);
    let run_historic = |req: &Value| {
        let req = RequestV1::parse(req.to_string().as_bytes()).unwrap();
        serde_json::from_slice::<Value>(&service.execute(token, req).unwrap().encode()).unwrap()
    };
    let mut historic_request = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},"operation":"knowledge.source.schedule_delete",
        "source_ref":"source","expected_deletion_revision":0,"idempotency_key":"historical-source","preview":true});
    let proposed = run_historic(&historic_request);
    let historic_proof = Digest::of_bytes(b"separate historical verifier proof");
    owners[3]
        .execute(
            "INSERT INTO source_stepup VALUES(?,?,1,1,301,0)",
            rusqlite::params![
                historic_proof.as_str(),
                proposed["result"]["statement"].as_str().unwrap()
            ],
        )
        .unwrap();
    historic_request["statement"] = proposed["result"]["statement"].clone();
    historic_request["confirmation"] = proposed["result"]["confirmation"].clone();
    historic_request["proof_id"] = json!(historic_proof.as_str());
    historic_request["preview"] = json!(false);
    let historical_receipt = run_historic(&historic_request);
    let deadline = historical_receipt["result"]["undo_until"].as_i64().unwrap();
    assert_eq!(deadline, 604801);
    let mut purge = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},"operation":"knowledge.source.purge",
        "source":"source","source_kind":"legacy","deletion_revision":1,"receipt_digest":historical_receipt["result"]["receipt_digest"],"purge_id":"issued","preview":true});
    assert!(service
        .execute(
            token,
            RequestV1::parse(purge.to_string().as_bytes()).unwrap()
        )
        .is_err());
    let purge_owner = LifecycleOwner {
        source_time: |guard| {
            if guard.still_valid() {
                Ok(604801)
            } else {
                Err(writ_policy_management_lab::Error::Unauthorized)
            }
        },
        ..historic_owner
    };
    let post_grace = Service::new(&store, Some(&auth)).with_knowledge_lifecycle(&purge_owner);
    let run_purge = |req: &Value| {
        post_grace
            .execute(token, RequestV1::parse(req.to_string().as_bytes()).unwrap())
            .map(|r| serde_json::from_slice::<Value>(&r.encode()).unwrap())
    };
    // This independently owned original AuditEvent explicitly carried both the
    // source ID and digest. An empty or incomplete archive has no authority.
    assert!(run_purge(&purge).is_err());
    let canonical_hash = |v: &Value| {
        let doc = writ_kernel::json::parse(&serde_json::to_vec(v).unwrap()).unwrap();
        writ_kernel::json::digest(&doc).unwrap().to_string()
    };
    let genesis = canonical_hash(
        &json!({"contract":"writ-source-decision-archive/1","scope":{"tenant":"tenant","project":project},
        "owner":"archive","generation":"generation"}),
    );
    let mut archived = json!({"contract_version":"2.0","tenant_id":"tenant","subject_id":"original-issuer","sequence":1,"event_id":"original-event",
        "occurred_at":"1970-01-01T00:00:00Z","previous_hash":genesis,"event_type":"decision.evidence",
        "payload":{"contract":"writ-decision-source-evidence/1","project":project,"decision_id":"existing-decision",
        "source_evidence":[{"source_ref":"source","digest":evidence}]}});
    let first_hash = canonical_hash(&archived);
    archived["event_hash"] = json!(first_hash);
    let retained = serde_json::to_vec(&archived).unwrap();
    owners[5]
        .execute(
            "INSERT INTO source_decision_records VALUES('tenant',?,1,?)",
            rusqlite::params![project, retained],
        )
        .unwrap();
    owners[5]
        .execute(
            "INSERT INTO source_decision_head VALUES('tenant',?,1,1,?,?,1)",
            rusqlite::params![
                project,
                first_hash,
                Digest::of_bytes(b"independent archive coverage").as_str()
            ],
        )
        .unwrap();
    let proposed_purge = run_purge(&purge).unwrap();
    purge["statement"] = proposed_purge["result"]["statement"].clone();
    purge["confirmation"] = proposed_purge["result"]["confirmation"].clone();
    purge["preview"] = json!(false);
    let proof = Digest::of_bytes(b"fresh authenticated post-grace challenge");
    purge["proof_id"] = json!(proof.as_str());
    assert!(run_purge(&purge).is_err());
    owners[3]
        .execute(
            "INSERT INTO source_stepup VALUES(?,?,1,604801,605101,0)",
            rusqlite::params![proof.as_str(), purge["statement"].as_str().unwrap()],
        )
        .unwrap();
    assert!(run_purge(&purge).is_err());
    owners[4]
        .execute(
            "INSERT INTO source_media_approval VALUES(?,1,?,1,0,604801,605101)",
            rusqlite::params![
                proposed_purge["result"]["plan_digest"].as_str().unwrap(),
                Digest::of_bytes(b"disposable media custodian inspection").as_str()
            ],
        )
        .unwrap();
    let historical_db = Connection::open(&historic).unwrap();
    // Simulate interruption after the durable prepare using an actual busy catalog.
    let busy = std::fs::File::open(knowledge.join("catalog.lock")).unwrap();
    busy.lock_shared().unwrap();
    assert!(run_purge(&purge).is_err());
    assert_eq!(
        historical_db
            .query_row("SELECT COUNT(*) FROM knowledge_erasure_jobs", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        1
    );
    drop(busy);
    owners[0]
        .execute("UPDATE source_eligibility SET blocked=1", [])
        .unwrap();
    assert!(run_purge(&purge).is_err());
    owners[0]
        .execute("UPDATE source_eligibility SET blocked=0", [])
        .unwrap();
    assert_eq!(
        run_purge(&purge).unwrap()["result"]["state"],
        "awaiting_publication"
    );
    assert_eq!(
        run_purge(&purge).unwrap()["result"]["state"],
        "awaiting_publication"
    );
    assert_eq!(
        historical_db
            .query_row("SELECT COUNT(*) FROM knowledge_purge_receipts", [], |r| r
                .get::<_, i64>(
                0
            ))
            .unwrap(),
        0
    );
    let current_pin = catalog.snapshot().unwrap();
    let current_generation = current_pin
        .catalog()
        .active_revision(kscope)
        .unwrap()
        .unwrap();
    historical_db.execute("UPDATE knowledge_publications SET checkpoint_revision=?,checkpoint_digest=?,generation=? WHERE tenant='tenant' AND project=?",
        rusqlite::params![current_pin.revision() as i64,current_pin.checkpoint_digest().as_str(),current_generation as i64,project]).unwrap();
    assert_eq!(
        run_purge(&purge).unwrap()["result"]["state"],
        "awaiting_media"
    );
    owners[4]
        .execute(
            "UPDATE source_media_approval SET external_copies_resolved=1",
            [],
        )
        .unwrap();
    // The independently timed original schedule has passed its seven-day grace.
    // Update only the disposable custodians' actual current presentations for the shipped clock.
    let current_time = i64::try_from(
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs(),
    )
    .unwrap();
    owners[3]
        .execute(
            "UPDATE source_stepup SET authenticated_at=?, expires=? WHERE proof_id=?",
            rusqlite::params![current_time, current_time + 280, proof.as_str()],
        )
        .unwrap();
    owners[4]
        .execute(
            "UPDATE source_media_approval SET valid_from=?, valid_until=?",
            rusqlite::params![current_time, current_time + 280],
        )
        .unwrap();
    let direct = lifecycle_at(purge.clone(), false, &historic, true);
    assert!(
        direct.status.success(),
        "{:?}",
        String::from_utf8_lossy(&direct.stdout)
    );
    let finished: Value = serde_json::from_slice(&direct.stdout).unwrap();
    assert_eq!(finished["result"]["state"], "committed");

    // Subsequent worker executions point at the independently selected successor.
    let committed_at: i64 = historical_db.query_row("SELECT committed_at FROM knowledge_purge_receipts WHERE tenant='tenant' AND project=? AND purge_id='issued'", [&project], |row| row.get(0)).unwrap();
    let source_db = historic.clone();
    let result = Command::new(&python)
        .arg("-B")
        .arg(modules.join("reconcile_source.py"))
        .arg(&source_db)
        .arg(&database)
        .args(["tenant", &project, "generation", "1048576", "issued"])
        .output()
        .unwrap();
    assert!(result.status.success(), "{:?}", result.stdout);
    let writer =
        SqliteAuthorityWriter::new(&database, scope.clone(), "generation".into(), 1048576).unwrap();
    let stale = json!({"memories":[],"edges":[{"scope":{"tenant":"tenant","project":project},
        "origin":"m0","origin_revision":1,"target":"m1","target_revision":1,"relation":"supports",
        "evidence":{"source_id":"source","evidence_sha256":evidence,"observed_at":1}}]});
    assert!(writer
        .reconcile(2, &stale.to_string(), "stale-edge")
        .is_err());
    let authority =
        SqliteAuthority::new(&database, scope.clone(), "generation".into(), 1048576).unwrap();
    let post = authority.restore_checkpoint().unwrap();
    assert_eq!(post.binding.revision, 2);
    assert_eq!(call(&project, "m0", json!({}))["ok"], false);
    runtime.block_on(async {
        let prior = graph.retained_checkpoint(&scope, 10).await.unwrap();
        let foreign = graph
            .retained_checkpoint(&authorities[1].1, 10)
            .await
            .unwrap();
        let publish = |purge: &str, digest: &str, at: i64| {
            let job = json!({"expected_revision":post.binding.revision,
                "observed_at":at,"previous_revision":prior.binding.revision,
                "previous_observed_at":prior.observed_at,"previous_digest":digest});
            let mut child = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"))
                .args(["reconcile-source-graph", purge])
                .env("WRIT_RECALL_PYTHON", &python)
                .env("WRIT_RECALL_MODULES", &modules)
                .env("WRIT_KNOWLEDGE_POLICY", &source_db)
                .env("WRIT_RECALL_DB", &database)
                .env("WRIT_RECALL_GENERATION", "generation")
                .env("WRIT_RECALL_TENANT", "tenant")
                .env("WRIT_RECALL_PROJECT", &project)
                .env("WRIT_RECALL_MAX_STATE_BYTES", "1048576")
                .env(
                    "WRIT_RECONCILIATION_NEO4J_ROOT_DER",
                    std::env::var_os("WRIT_RECALL_NEO4J_ROOT_DER").unwrap(),
                )
                .env("WRIT_RECONCILIATION_NEO4J_AUTHORITY", address.to_string())
                .env("WRIT_RECONCILIATION_NEO4J_USER", "neo4j")
                .env("WRIT_RECONCILIATION_NEO4J_PASSWORD_FILE", &graph_password)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            child
                .stdin
                .take()
                .unwrap()
                .write_all(job.to_string().as_bytes())
                .unwrap();
            child.wait_with_output().unwrap()
        };
        assert!(!publish("missing", &prior.digest, 10).status.success());
        assert!(!publish("issued", &"f".repeat(64), 10).status.success());
        assert!(!publish("issued", &prior.digest, 9).status.success());
        assert_eq!(graph.retained_checkpoint(&scope, 10).await.unwrap(), prior);
        let published = publish("issued", &prior.digest, committed_at);
        assert!(published.status.success(), "{:?}", published.stdout);
        let updated: Value = serde_json::from_slice(&published.stdout).unwrap();
        assert_eq!(
            updated["graph_digest"],
            graph
                .retained_checkpoint(&scope, committed_at)
                .await
                .unwrap()
                .digest
        );
        assert_eq!(
            published.stdout,
            publish("issued", &prior.digest, committed_at).stdout
        );
        assert_eq!(
            graph
                .retained_checkpoint(&authorities[1].1, 10)
                .await
                .unwrap(),
            foreign
        );
    });
    let verify = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},"operation":"knowledge.source.erasure_readback","source":"source",
        "source_kind":"legacy","purge_id":"issued","deletion_revision":1,"receipt_digest":historical_receipt["result"]["receipt_digest"]});
    let owner = LifecycleOwner {
        source_time: writ_local_management::source_lifecycle::local_time,
        ..purge_owner
    };
    let service = Service::new(&store, Some(&auth)).with_knowledge_lifecycle(&owner);
    let readback = service
        .execute(
            token,
            RequestV1::parse(verify.to_string().as_bytes()).unwrap(),
        )
        .unwrap();
    let confirmed: Value = serde_json::from_slice(&readback.encode()).unwrap();
    let paired = lifecycle_at(verify.clone(), false, &historic, true);
    assert!(
        paired.status.success(),
        "{:?}",
        String::from_utf8_lossy(&paired.stdout)
    );
    assert_eq!(
        serde_json::from_slice::<Value>(&paired.stdout).unwrap(),
        confirmed
    );
    assert_eq!(confirmed["result"]["catalogs"], 2);
    assert_eq!(
        confirmed["result"]["decision_archive"]["referring_records"],
        1
    );
    owners[5]
        .execute("DELETE FROM source_decision_records WHERE sequence=1", [])
        .unwrap();
    assert!(service
        .execute(
            token,
            RequestV1::parse(verify.to_string().as_bytes()).unwrap()
        )
        .is_err());
    // Restoring only an ID while substituting an independently sourced digest
    // fails the retained chain and the pre-erasure referring-record commitment.
    archived["payload"]["source_evidence"][0]["digest"] = json!(shared.as_str());
    owners[5]
        .execute(
            "INSERT INTO source_decision_records VALUES('tenant',?,1,?)",
            rusqlite::params![project, serde_json::to_vec(&archived).unwrap()],
        )
        .unwrap();
    assert!(service
        .execute(
            token,
            RequestV1::parse(verify.to_string().as_bytes()).unwrap()
        )
        .is_err());
    owners[5]
        .execute(
            "UPDATE source_decision_records SET document=? WHERE sequence=1",
            [retained],
        )
        .unwrap();

    assert_eq!(confirmed["result"]["recall"]["reviewed_revisions"], 205);
    historical_db
        .execute("DELETE FROM knowledge_purge_members WHERE exclusive=0", [])
        .unwrap();
    assert!(service
        .execute(
            token,
            RequestV1::parse(verify.to_string().as_bytes()).unwrap()
        )
        .is_err());
    let remaining = call(&project, "m0", json!({}));
    assert_eq!(remaining["result"]["edges"], json!([]));
    assert_eq!(
        remaining["result"]["nodes"][0]["review_status"],
        "needs_review"
    );
    let open = call(&project, "m4", json!({}));
    assert_eq!(open["result"]["edges"], json!([]));
    writer.revoke_consent(2, "consent-1", 2, "revoke").unwrap();
    assert_eq!(call(&project, "m0", json!({}))["ok"], false);
    drop(db);
    std::fs::remove_dir_all(root).unwrap();
}
