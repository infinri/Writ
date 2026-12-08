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
        ("manual", "needle companion", 16),
    ];
    let ids: Vec<_> = records
        .iter()
        .map(|(_, s, _)| Digest::of_bytes(s.as_bytes()))
        .collect();
    // The same digest also has a real observation outside the allowed source
    // window. Even its source name must stay out of the browse projection.
    let (prior, _) = catalog
        .record(
            0,
            scope,
            records[0].1.as_bytes().to_vec(),
            Observation {
                source_ref: "excluded-alias".into(),
                observed_at_unix_secs: 14,
            },
        )
        .unwrap();
    let (rev, generation) = catalog
        .record_and_refresh(
            prior,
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
    let invoke = |operation: &str, project: &str, fields: serde_json::Value, html: bool| {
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
        let mut request = serde_json::json!({"version":"/manage/v1","operation":format!("knowledge.{operation}"),
                         "scope":{"tenant":"tenant","project":project}});
        request
            .as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        let request = request.to_string();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(request.as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let raw = |operation: &str, project: &str, html: bool| {
        invoke(
            operation,
            project,
            serde_json::json!({"query":"needle eligible"}),
            html,
        )
    };
    let page = |project: &str, fields: serde_json::Value| {
        let r = invoke("browse", project, fields, false);
        serde_json::from_slice::<serde_json::Value>(&r.stdout).unwrap()
    };
    assert_eq!(page("project", serde_json::json!({"limit":1}))["ok"], false);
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
    let first_page = page("project", serde_json::json!({"limit":1}));
    assert_eq!(first_page["ok"], true);
    let first_page = &first_page["result"];
    let cursor = serde_json::json!({"limit":1,"after":first_page["next_after"],"selection_digest":first_page["selection_digest"]});
    let second_page = page("project", cursor.clone());
    let second_page = &second_page["result"];
    assert!(second_page["next_after"].is_null());
    let first = &first_page["documents"][0];
    let second = &second_page["documents"][0];
    let mut expected = [ids[0].as_str(), ids[3].as_str()];
    expected.sort();
    assert_eq!(first["digest"], expected[0]);
    assert_eq!(second["digest"], expected[1]);
    for doc in [first, second] {
        assert_eq!(doc["source"], "manual");
        assert!(doc["excerpt"].as_str().unwrap().contains("needle"));
        assert!(!doc.to_string().contains("excluded-alias"));
    }
    assert_eq!(page("other", cursor.clone())["ok"], false);
    assert_eq!(
        page("project", serde_json::json!({"limit":51}))["ok"],
        false
    );
    let browse_html = invoke("browse", "project", serde_json::json!({"limit":2}), true);
    assert!(browse_html.status.success());
    let browse_html = String::from_utf8(browse_html.stdout).unwrap();
    assert!(browse_html.contains("Content digest") && browse_html.contains("needle companion"));
    assert!(!browse_html.contains("obsolete") && !browse_html.contains("archived"));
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
    assert_eq!(rows.len(), 2);
    assert_eq!(
        rows[0].get("text"),
        Some(&json::s("needle eligible <em>source</em> & context"))
    );
    // The Advanced score is the installed reader's ranking, including its tie
    // ordering and current source windows.
    let snapshot = catalog.snapshot().unwrap();
    let mut windows = evidence_catalog::SourceWindows::default();
    windows.insert("manual", 10, 20).unwrap();
    let expected_hits = DurableCatalog::with_selected_reader(
        &root,
        evidence_catalog::ReadPin {
            scope,
            checkpoint_digest: snapshot.checkpoint_digest(),
            checkpoint_revision: rev,
            generation,
        },
        evidence_catalog::ReadLimits {
            max_postings: 500_000,
            max_matches: 50,
            context_bytes: 65536,
        },
        Some(&windows),
        |reader| {
            reader
                .retrieve("needle eligible")
                .unwrap()
                .into_iter()
                .map(|hit| {
                    (
                        hit.evidence.digest().as_str().to_owned(),
                        hit.matched_terms as i64,
                    )
                })
                .collect::<Vec<_>>()
        },
    )
    .unwrap();
    for (row, (digest, score)) in rows.iter().zip(expected_hits) {
        assert_eq!(row.get("digest"), Some(&json::s(&digest)));
        assert_eq!(row.get("matched_terms"), Some(&Value::Int(score)));
    }
    let inspect = call("inspect", "project");
    let inspected = inspect.get("result").unwrap();
    assert_eq!(inspected.get("eligible_candidates"), Some(&Value::Int(2)));
    let hit = &inspected.get("matches").unwrap().as_arr().unwrap()[0];
    assert_eq!(hit.get("digest"), rows[0].get("digest"));
    assert!(hit.get("text").is_none());
    assert_eq!(call("search", "other").get("ok"), Some(&Value::Bool(false)));
    db.execute("DELETE FROM knowledge_sources", []).unwrap();
    assert_eq!(page("project", cursor.clone())["ok"], false);
    assert_eq!(
        page("project", serde_json::json!({"limit":50}))["result"]["documents"],
        serde_json::json!([])
    );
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
