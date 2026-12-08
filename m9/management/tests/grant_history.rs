#![allow(clippy::unwrap_used)]
mod common;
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
    common::credential(&credential, token).unwrap();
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
        // The credential-file checks can refuse before the child reads stdin.
        if let Err(error) = command.stdin.take().unwrap().write_all(body.as_bytes()) {
            assert_eq!(error.kind(), std::io::ErrorKind::BrokenPipe);
        }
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
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&credential, fs::Permissions::from_mode(0o640)).unwrap();
        assert_eq!(call("one", "").get("ok"), Some(&Value::Bool(false)));
        fs::set_permissions(&credential, fs::Permissions::from_mode(0o400)).unwrap();
        let pinned = root.join("private-token");
        fs::rename(&credential, &pinned).unwrap();
        std::os::unix::fs::symlink(&pinned, &credential).unwrap();
        assert_eq!(call("one", "").get("ok"), Some(&Value::Bool(false)));
        fs::remove_file(&credential).unwrap();
        fs::rename(&pinned, &credential).unwrap();
    }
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
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let directory = root.join("review");
        fs::create_dir(&directory).unwrap();
        fs::set_permissions(&directory, fs::Permissions::from_mode(0o700)).unwrap();
        let archive = directory.join("history.jsonl");
        let review = |verb: &str| {
            let mut cmd = Command::new("python3");
            cmd.arg("-B")
                .arg(concat!(env!("CARGO_MANIFEST_DIR"), "/../access_review.py"))
                .arg(verb)
                .arg(&archive)
                .args(["--tenant", "tenant", "--project", "one"])
                .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity);
            cmd
        };
        let write = || {
            review("export")
                .args([
                    "--manage",
                    env!("CARGO_BIN_EXE_writ-manage-local"),
                    "--management-db",
                ])
                .arg(&store)
                .arg("--credential")
                .arg(&credential)
                .arg("--through")
                .arg(end.to_string())
                .output()
                .unwrap()
        };
        let written = write();
        assert!(
            written.status.success(),
            "{}",
            String::from_utf8_lossy(&written.stderr)
        );
        assert_eq!(written.stdout, write().stdout);
        let digest = std::str::from_utf8(&written.stdout).unwrap().trim();
        let check = || {
            review("verify")
                .args(["--sha256", digest])
                .output()
                .unwrap()
        };
        let verified = check();
        assert!(
            verified.status.success(),
            "{}",
            String::from_utf8_lossy(&verified.stderr)
        );
        assert_eq!(
            json::parse(&verified.stdout).unwrap().get("events"),
            Some(&Value::Int(102))
        );
        let assignments = || {
            review("assignments")
                .args(["--sha256", digest])
                .output()
                .unwrap()
        };
        let report = assignments();
        assert!(report.status.success());
        let rows: Vec<_> = std::str::from_utf8(&report.stdout)
            .unwrap()
            .lines()
            .map(|line| json::parse(line.as_bytes()).unwrap())
            .collect();
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0].get("through"), Some(&Value::Int(end)));
        for (row, role) in rows[1..].iter().zip(["security-auditor", "viewer"]) {
            assert_eq!(row.get("subject"), Some(&json::s("reviewer")));
            assert_eq!(row.get("role"), Some(&json::s(role)));
        }
        let bytes = fs::read_to_string(&archive).unwrap();
        let (first, last) = bytes.split_once('\n').unwrap();
        for altered in [
            last.to_owned(),
            format!("{last}{first}\n"),
            bytes.replace("reader", "other"),
        ] {
            fs::write(&archive, altered).unwrap();
            assert!(!check().status.success());
            let refused = assignments();
            assert!(!refused.status.success());
            assert!(refused.stdout.is_empty());
            assert!(!write().status.success());
        }
    }
    db.execute(
        "DELETE FROM scoped_grants WHERE subject='reviewer' AND role='security-auditor'",
        [],
    )
    .unwrap();
    assert_eq!(call("one", &cursor).get("ok"), Some(&Value::Bool(false)));
    drop(db);
    fs::remove_dir_all(root).unwrap();
}
