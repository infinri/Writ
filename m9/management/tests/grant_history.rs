#![allow(clippy::unwrap_used)]
mod common;
use rusqlite::Connection;
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::{identity::CATALOG_SCHEMA, Store};

#[test]
fn auditor_exports_one_immutable_scope_across_pages_and_reauthorization() {
    let root = std::env::temp_dir().join(format!("writ-grant-history-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let (management, review_script, interpreter) =
        match std::env::var_os("WRIT_TEST_NATIVE_DELIVERY").map(PathBuf::from) {
            Some(stage) => (
                stage.join("bin/writ-manage-local"),
                stage.join("m9/access_review.py"),
                "/usr/bin/python3",
            ),
            None => (
                PathBuf::from(env!("CARGO_BIN_EXE_writ-manage-local")),
                Path::new(env!("CARGO_MANIFEST_DIR")).join("../access_review.py"),
                "python3",
            ),
        };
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
        let mut command = Command::new(&management)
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
    // Private conventional copies at two recovery points. The installed read still
    // compares the selected recovered history under current auditor authority.
    let stale = root.join("stale.sqlite");
    db.execute("VACUUM INTO ?", [stale.to_str().unwrap()])
        .unwrap();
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
    let restored = root.join("restored-identity.sqlite");
    db.execute("VACUUM INTO ?", [restored.to_str().unwrap()])
        .unwrap();
    let restored_store = root.join("restored-management.sqlite");
    Connection::open(&store)
        .unwrap()
        .execute("VACUUM INTO ?", [restored_store.to_str().unwrap()])
        .unwrap();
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
            let mut cmd = Command::new(interpreter);
            cmd.args(["-E", "-s", "-S", "-B"])
                .arg(&review_script)
                .arg(verb)
                .arg(&archive)
                .args(["--tenant", "tenant", "--project", "one"])
                .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity);
            cmd
        };
        let write = || {
            review("export")
                .arg("--manage")
                .arg(&management)
                .arg("--management-db")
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
        let compare = |identity: &std::path::Path| {
            review("verify-restored")
                .args(["--sha256", digest, "--manage"])
                .arg(&management)
                .arg("--management-db")
                .arg(&restored_store)
                .arg("--identity-db")
                .arg(identity)
                .arg("--credential")
                .arg(&credential)
                .output()
                .unwrap()
        };
        let verified_restore = compare(&restored);
        assert!(
            verified_restore.status.success(),
            "{}",
            String::from_utf8_lossy(&verified_restore.stderr)
        );
        assert_eq!(
            json::parse(&verified_restore.stdout)
                .unwrap()
                .get("through"),
            Some(&Value::Int(end))
        );
        #[cfg(target_os = "linux")]
        let encrypted_review = |phase: &str| {
            let result = Command::new(interpreter)
                .args(["-E", "-s", "-S", "-B"])
                .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/encrypted_grant_history.py"))
                .arg(phase)
                .arg(&review_script)
                .arg(&management)
                .arg(&root)
                .arg(end.to_string())
                .arg(digest)
                .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
                .output()
                .unwrap();
            assert!(
                result.status.success(),
                "{}",
                String::from_utf8_lossy(&result.stderr)
            );
        };
        #[cfg(target_os = "linux")]
        encrypted_review("authorized");
        // The ambient source has gained another grant, and the earlier copy misses the tail.
        let later = root.join("later.sqlite");
        db.execute("VACUUM INTO ?", [later.to_str().unwrap()])
            .unwrap();
        for catalog in [&later, &stale, &identity] {
            let rejected = compare(catalog);
            assert!(!rejected.status.success());
            assert!(rejected.stdout.is_empty());
        }
        // Rebuild a different history up to exactly the retained sequence, through the
        // normal insert/delete triggers. A matching head alone cannot pass.
        let divergent = Connection::open(&stale).unwrap();
        for _ in 0..50 {
            divergent
                .execute(
                    "INSERT INTO scoped_grants VALUES('reader','tenant','one','viewer')",
                    [],
                )
                .unwrap();
            divergent.execute("DELETE FROM scoped_grants WHERE subject='reader' AND tenant='tenant' AND project='one' AND role='viewer'", []).unwrap();
        }
        assert_eq!(
            divergent
                .query_row(
                    "SELECT max(seq) FROM credential_audit WHERE tenant='tenant' AND project='one'",
                    [],
                    |r| r.get::<_, i64>(0)
                )
                .unwrap(),
            end
        );
        let rejected = compare(&stale);
        assert!(!rejected.status.success());
        assert!(rejected.stdout.is_empty());
        // Recovered credentials and grants never authenticate a reader. A change
        // to a credential in a recovered copy cannot revoke the live reviewer.
        let old_credential = root.join("old-credential.sqlite");
        Connection::open(&restored)
            .unwrap()
            .execute("VACUUM INTO ?", [old_credential.to_str().unwrap()])
            .unwrap();
        Connection::open(&old_credential)
            .unwrap()
            .execute(
                "UPDATE credentials SET revoked=1 WHERE subject='reviewer'",
                [],
            )
            .unwrap();
        assert!(compare(&old_credential).status.success());
        assert!(!String::from_utf8_lossy(&verified_restore.stdout).contains(root.to_str().unwrap()));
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
        fs::write(&archive, bytes).unwrap();
        let assert_denied = || {
            let rejected = compare(&restored);
            assert!(!rejected.status.success());
            assert!(rejected.stdout.is_empty());
            assert_eq!(
                rejected.stderr,
                b"restored grant history could not be verified\n"
            );
        };
        // Revoke only at the current authority. The recovered file still has
        // the original role and active credential, even after both refusals.
        db.execute(
            "DELETE FROM scoped_grants WHERE subject='reviewer' AND role='security-auditor'",
            [],
        )
        .unwrap();
        assert_denied();
        #[cfg(target_os = "linux")]
        encrypted_review("revoked");
        db.execute(
            "INSERT INTO scoped_grants VALUES('reviewer','tenant','one','security-auditor')",
            [],
        )
        .unwrap();
        db.execute(
            "UPDATE credentials SET revoked=1 WHERE subject='reviewer'",
            [],
        )
        .unwrap();
        assert_denied();
        assert_eq!(
            Connection::open(&restored)
                .unwrap()
                .query_row(
                    "SELECT revoked FROM credentials WHERE subject='reviewer'",
                    [],
                    |row| row.get::<_, i64>(0),
                )
                .unwrap(),
            0
        );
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
