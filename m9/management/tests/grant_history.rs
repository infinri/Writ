#![allow(clippy::unwrap_used)]
use rusqlite::Connection;
use std::{
    fs,
    io::Write,
    process::{Command, Stdio},
};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::{identity::CATALOG_SCHEMA, Store};

#[test]
fn auditor_exports_one_immutable_scope_across_pages_and_reauthorization() {
    let root = std::env::temp_dir().join(format!("writ-grant-history-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let store = root.join("management.sqlite");
    Store::create(&store).unwrap();
    let identity = root.join("identity.sqlite");
    let db = Connection::open(&identity).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    let token = b"01234567890123456789012345678901";
    let credential = root.join("credential");
    fs::write(&credential, token).unwrap();
    db.execute_batch(
        "INSERT INTO principals VALUES('reviewer','management',1),('reader','management',1);
        INSERT INTO scoped_grants VALUES('reviewer','tenant','one','viewer'),
        ('reader','other','two','publisher');",
    )
    .unwrap();
    db.execute(
        "INSERT INTO credentials VALUES(?,'reviewer',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();
    let call = |project: &str, cursor: &str| {
        let body = format!(
            r#"{{"version":"/manage/v1","scope":{{"tenant":"tenant","project":"{project}"}},"operation":"identity.grant-history"{cursor}}}"#
        );
        let mut command = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"))
            .arg("audit")
            .arg(&store)
            .arg(&credential)
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        command
            .stdin
            .take()
            .unwrap()
            .write_all(body.as_bytes())
            .unwrap();
        let out = command.wait_with_output().unwrap();
        let response = json::parse(&out.stdout).unwrap();
        assert_eq!(
            out.status.success(),
            response.get("ok").and_then(Value::as_bool).unwrap()
        );
        response
    };
    assert_eq!(call("one", "").get("ok"), Some(&Value::Bool(false)));
    db.execute(
        "INSERT INTO scoped_grants VALUES('reviewer','tenant','one','security-auditor')",
        [],
    )
    .unwrap();
    assert_eq!(call("two", "").get("ok"), Some(&Value::Bool(false)));
    for _ in 0..50 {
        db.execute(
            "INSERT INTO memory_stewards VALUES('reader','tenant','one')",
            [],
        )
        .unwrap();
        db.execute("DELETE FROM memory_stewards WHERE subject='reader'", [])
            .unwrap();
    }
    let result = call("one", "");
    let export = result.get("result").unwrap();
    let page = export.get("page").unwrap();
    assert_eq!(
        export.get("page_digest"),
        Some(&json::s(
            Digest::of_bytes(page.to_json_text().as_bytes()).as_str()
        ))
    );
    assert_eq!(page.get("events").unwrap().as_arr().unwrap().len(), 100);
    assert!(!page.to_json_text().contains("publisher"));
    assert!(!page.to_json_text().contains("fingerprint"));
    let end = page.get("through").unwrap().as_int().unwrap();
    let next = page.get("next_after").unwrap().as_int().unwrap();
    let cursor = format!(r#","after":{next},"through":{end}"#);
    db.execute(
        "INSERT INTO scoped_grants VALUES('reader','tenant','one','viewer')",
        [],
    )
    .unwrap();
    let tail = call("one", &cursor);
    let page = tail.get("result").unwrap().get("page").unwrap();
    let events = page.get("events").unwrap().as_arr().unwrap();
    assert_eq!(events.len(), 2);
    assert_eq!(events[1].get("role"), Some(&json::s("memory-steward")));
    assert_eq!(page.get("next_after"), Some(&Value::Null));
    assert_eq!(tail, call("one", &cursor));
    db.execute(
        "DELETE FROM scoped_grants WHERE subject='reviewer' AND role='security-auditor'",
        [],
    )
    .unwrap();
    assert_eq!(call("one", &cursor).get("ok"), Some(&Value::Bool(false)));
    drop(db);
    fs::remove_dir_all(root).unwrap();
}
