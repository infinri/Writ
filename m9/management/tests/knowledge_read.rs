#![allow(clippy::unwrap_used)]

mod common;
use evidence_catalog::{DurableCatalog, Observation, Scope};
use rusqlite::{params, Connection};
use std::{
    fs,
    io::Write,
    process::{Command, Stdio},
};
use writ_kernel::json::{self, Digest, Value};
use writ_local_management::knowledge::POLICY_SCHEMA;
use writ_policy_management_lab::{identity::CATALOG_SCHEMA, Store};

#[test]
fn managed_search_and_inspection_use_current_scoped_policy_and_catalog() {
    let root = std::env::temp_dir().join(format!("writ-managed-search-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let catalog = DurableCatalog::create(&root, 1024).unwrap();
    let scope = Scope {
        tenant: "tenant",
        project: "project",
    };
    let records = [
        ("manual", "needle eligible <em>source</em> & context", 15),
        ("manual", "needle obsolete", 4),
        ("archive", "needle archived", 15),
    ];
    let ids: Vec<_> = records
        .iter()
        .map(|(_, s, _)| Digest::of_bytes(s.as_bytes()))
        .collect();
    let (rev, generation) = catalog
        .record_and_refresh(
            0,
            scope,
            None,
            records
                .iter()
                .map(|(name, text, at)| {
                    (
                        text.as_bytes().to_vec(),
                        Observation {
                            source_ref: name.to_string(),
                            observed_at_unix_secs: *at,
                        },
                    )
                })
                .collect(),
            &ids.iter().map(Digest::as_str).collect::<Vec<_>>(),
        )
        .unwrap();
    let policy = root.join("policy.db");
    let db = Connection::open(&policy).unwrap();
    db.execute_batch(POLICY_SCHEMA).unwrap();
    let snapshot = catalog.snapshot().unwrap();
    db.execute(
        "INSERT INTO knowledge_publications VALUES ('tenant','project',?,?,?,?)",
        params![
            Digest::of_bytes(b"scope policy").as_str(),
            rev as i64,
            snapshot.checkpoint_digest().as_str(),
            generation as i64
        ],
    )
    .unwrap();
    db.execute(
        "INSERT INTO knowledge_sources VALUES ('tenant','project','manual',10,20)",
        [],
    )
    .unwrap();
    let identity = root.join("identity.db");
    let owner = Connection::open(&identity).unwrap();
    owner.execute_batch(CATALOG_SCHEMA).unwrap();
    let token = b"01234567890123456789012345678901";
    let credential = root.join("credential");
    common::credential(&credential, token).unwrap();
    owner
        .execute("INSERT INTO principals VALUES ('user','management',1)", [])
        .unwrap();
    owner
        .execute(
            "INSERT INTO credentials VALUES (?,'user',0,4102444800,0)",
            [Digest::of_bytes(token).as_str()],
        )
        .unwrap();
    let program = env!("CARGO_BIN_EXE_writ-manage-local");
    let store = root.join("management.db");
    Store::create(&store).unwrap();
    let raw = |operation: &str, project: &str, html: bool| {
        let mut child = Command::new(program)
            .arg("knowledge")
            .arg(&store)
            .arg(&credential)
            .args(html.then_some("--html"))
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
            .env("WRIT_KNOWLEDGE_POLICY", &policy)
            .env("WRIT_KNOWLEDGE_CATALOG", &root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let request = format!(
            r#"{{"version":"/manage/v1","operation":"knowledge.{operation}","scope":{{"tenant":"tenant","project":"{project}"}},"query":"needle"}}"#
        );
        child
            .stdin
            .take()
            .unwrap()
            .write_all(request.as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let call = |operation: &str, project: &str| {
        let output = raw(operation, project, false);
        let response = json::parse(&output.stdout).unwrap();
        assert_eq!(
            output.status.success(),
            response.get("ok").and_then(Value::as_bool).unwrap()
        );
        response
    };
    assert_eq!(
        call("search", "project").get("ok"),
        Some(&Value::Bool(false))
    );
    owner
        .execute(
            "INSERT INTO scoped_grants VALUES ('user','tenant','project','viewer')",
            [],
        )
        .unwrap();
    let html = raw("search", "project", true);
    assert!(html.status.success());
    let html = String::from_utf8(html.stdout).unwrap();
    assert!(html.contains("needle eligible &lt;em&gt;source&lt;/em&gt; &amp; context"));
    assert!(!html.contains("<em>source"));
    assert!(html.contains("Content-Security-Policy"));
    let inspection = raw("inspect", "project", true);
    assert!(inspection.status.success());
    assert!(!String::from_utf8_lossy(&inspection.stdout).contains("needle eligible"));
    assert!(!raw("search", "elsewhere", true).status.success());
    let search = call("search", "project");
    let rows = search
        .get("result")
        .unwrap()
        .get("matches")
        .unwrap()
        .as_arr()
        .unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(
        rows[0].get("text"),
        Some(&json::s("needle eligible <em>source</em> & context"))
    );
    let inspect = call("inspect", "project");
    let inspected = inspect.get("result").unwrap();
    assert_eq!(inspected.get("eligible_candidates"), Some(&Value::Int(1)));
    let hit = &inspected.get("matches").unwrap().as_arr().unwrap()[0];
    assert_eq!(hit.get("digest"), rows[0].get("digest"));
    assert!(hit.get("text").is_none());
    assert_eq!(call("search", "other").get("ok"), Some(&Value::Bool(false)));
    db.execute("DELETE FROM knowledge_sources", []).unwrap();
    assert!(call("search", "project")
        .get("result")
        .unwrap()
        .get("matches")
        .unwrap()
        .as_arr()
        .unwrap()
        .is_empty());
    db.execute(
        "UPDATE knowledge_publications SET generation=generation+1",
        [],
    )
    .unwrap();
    assert_eq!(
        call("inspect", "project").get("ok"),
        Some(&Value::Bool(false))
    );
    db.execute(
        "UPDATE knowledge_publications SET generation=generation-1",
        [],
    )
    .unwrap();
    owner
        .execute("UPDATE credentials SET revoked=1", [])
        .unwrap();
    assert_eq!(
        call("inspect", "project").get("ok"),
        Some(&Value::Bool(false))
    );
    drop((owner, db));
    fs::remove_dir_all(root).unwrap();
}
