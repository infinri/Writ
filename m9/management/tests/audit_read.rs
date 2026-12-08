#![allow(clippy::unwrap_used)]
mod common;

use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
};
use writ_kernel::json::Digest;
use writ_policy_management_lab::{audit::REPLICA_SCHEMA, identity::CATALOG_SCHEMA, Store};

#[test]
fn local_audit_reads_committed_owner_receipts_and_redacted_scoped_events() {
    let root = std::env::temp_dir().join(format!("writ-local-audit-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let management = root.join("management.db");
    Store::create(&management).unwrap();
    let path = root.join("identity.db");
    let db = Connection::open(&path).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    db.execute_batch(
        "INSERT INTO principals VALUES('human','management',1);
        INSERT INTO scoped_grants VALUES('human','local','docs','viewer'),
            ('human','local','docs','policy-author');",
    )
    .unwrap();
    let token = b"test-local-management-session-credential";
    db.execute(
        "INSERT INTO credentials VALUES(?,'human',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();
    let credential = root.join("credential");
    common::credential(&credential, token).unwrap();
    let scope = json!({"tenant":"local","project":"docs"});
    let candidate: Value = serde_json::from_str(include_str!(
        "../../../m6/compiler/fixtures/permit.input.json"
    ))
    .unwrap();
    let mutation = json!({"version":"/manage/v1","scope":scope,"operation":"create","id":"lab",
        "expected_revision":0,"idempotency_key":"private-draft-key","preview":false,"candidate":candidate});
    let delivery = std::env::var_os("WRIT_TEST_NATIVE_DELIVERY").map(PathBuf::from);
    let binary = delivery.as_ref().map_or_else(
        || PathBuf::from(env!("CARGO_BIN_EXE_writ-manage-local")),
        |dir| dir.join("bin/writ-manage-local"),
    );
    let call = |family: &str, source: Option<&Path>, body: Value, html: bool| -> Output {
        let mut command = Command::new(&binary);
        command
            .arg(family)
            .arg(&management)
            .arg(&credential)
            .env_clear()
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &path);
        if html {
            command.arg("--html");
        }
        if let Some(replica) = source {
            command.env("WRIT_MANAGEMENT_AUDIT_DB", replica);
        } else {
            command.env("WRIT_MANAGEMENT_AUDIT_SOURCE", "draft-owner");
        }
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(body.to_string().as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let read = |source: Option<&Path>, body: Value, html: bool| call("audit", source, body, html);
    let policy = |body: Value, html: bool| call("policy", None, body, html);
    let mut preview = mutation.clone();
    preview["preview"] = json!(true);
    assert!(!policy(mutation.clone(), true).status.success());
    let html = policy(preview, true);
    assert!(
        html.status.success()
            && String::from_utf8(html.stdout)
                .unwrap()
                .contains("Proposed revision 1")
    );
    let created = policy(mutation.clone(), false);
    assert!(created.status.success());
    assert_eq!(created.stdout, policy(mutation, false).stdout);
    let created: Value = serde_json::from_slice(&created.stdout).unwrap();
    let get = json!({"version":"/manage/v1","scope":scope,"operation":"get","draft":{"id":"lab","revision":1}});
    let version = policy(get.clone(), true);
    assert!(
        version.status.success()
            && String::from_utf8(version.stdout)
                .unwrap()
                .contains("Content digest")
    );
    let mut foreign = get.clone();
    foreign["scope"]["project"] = json!("other");
    assert!(!policy(foreign, true).status.success());
    let own = call(
        "identity",
        None,
        json!({"version":"/manage/v1","scope":scope,"operation":"identity.credential"}),
        true,
    );
    assert!(own.status.success());
    let own = String::from_utf8(own.stdout).unwrap();
    assert!(
        own.contains("management-authentication")
            && !own.contains(std::str::from_utf8(token).unwrap())
    );
    let history =
        json!({"version":"/manage/v1","scope":scope,"operation":"identity.grant-history"});
    assert!(!read(None, history.clone(), true).status.success());
    db.execute(
        "INSERT INTO scoped_grants VALUES('human','local','docs','security-auditor')",
        [],
    )
    .unwrap();
    let grants = read(None, history, true);
    assert!(
        grants.status.success()
            && String::from_utf8(grants.stdout)
                .unwrap()
                .contains("security-auditor")
    );
    db.execute(
        "DELETE FROM scoped_grants WHERE subject='human' AND role='security-auditor'",
        [],
    )
    .unwrap();
    let search = json!({"version":"/manage/v1","scope":scope,"operation":"audit.search","action_kind":"draft.create"});
    let result = read(None, search, false);
    assert!(result.status.success());
    let result: Value = serde_json::from_slice(&result.stdout).unwrap();
    let event = &result["result"]["events"][0];
    assert_eq!(
        event["explanation"]["source_audit_id"],
        created["result"]["audit_id"]
    );
    let explain = json!({"version":"/manage/v1","scope":scope,"operation":"audit.explain","event_id":event["event_id"]});
    let view = read(None, explain, true);
    assert!(view.status.success());
    let page = String::from_utf8(view.stdout).unwrap();
    assert!(page.contains("draft.create") && page.contains("committed the version"));
    assert!(!page.contains("private-draft-key"));

    let replica = root.join("replica.db");
    let events = Connection::open(&replica).unwrap();
    let schema = delivery.as_ref().map_or_else(
        || REPLICA_SCHEMA.to_owned(),
        |dir| fs::read_to_string(dir.join("m6/management/src/audit_replica.sql")).unwrap(),
    );
    events.execute_batch(&schema).unwrap();
    events.execute_batch(r#"INSERT INTO audit_events VALUES
        ('local','docs',1,'dispatch-1','effect.interrupted','2026-12-01T12:00:00Z','trace-1',NULL,NULL,NULL,
            'dispatched',NULL,'{"secret":"test-canary"}'),
        ('local','other',1,'other-receipt','effect.receipt','2026-12-01T12:00:00Z','trace-1',NULL,NULL,NULL,
            'observed_success',NULL,'{}');"#).unwrap();
    let timeline = json!({"version":"/manage/v1","scope":scope,"operation":"audit.timeline","trace_id":"trace-1"});
    let view = read(Some(&replica), timeline.clone(), true);
    assert!(view.status.success());
    let page = String::from_utf8(view.stdout).unwrap();
    assert!(page.contains("UNKNOWN_RECONCILE"));
    assert!(!page.contains("other-receipt") && !page.contains("test-canary"));
    let mut foreign = timeline.clone();
    foreign["scope"]["project"] = json!("other");
    assert!(!read(Some(&replica), foreign, true).status.success());
    db.execute(
        "DELETE FROM scoped_grants WHERE subject='human' AND role='viewer'",
        [],
    )
    .unwrap();
    assert!(!read(Some(&replica), timeline, false).status.success());
    if delivery.is_some() {
        assert!(Command::new("/usr/bin/python3")
            .arg("-B")
            .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("../test_browser_management.py"))
            .env("WRIT_TEST_MANAGEMENT", &binary)
            .status()
            .unwrap()
            .success());
    }
    fs::remove_dir_all(root).unwrap();
}
