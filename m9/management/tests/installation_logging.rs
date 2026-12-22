#![allow(clippy::unwrap_used)]
mod common;
use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    process::{Command, Stdio},
};
use writ_kernel::json::Digest;
use writ_policy_management_lab::{identity::CATALOG_SCHEMA, Store};

#[test]
fn human_installation_admin_reviews_audits_replays_and_applies_component_logging() {
    let root =
        std::env::temp_dir().join(format!("writ-installation-logging-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let management = root.join("management.sqlite");
    Store::create(&management).unwrap();
    let identity = root.join("identity.sqlite");
    let db = Connection::open(&identity).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    let settings = root.join("settings.sqlite");
    let owner = Connection::open(&settings).unwrap();
    owner
        .execute_batch(writ_local_management::installation_logging::SCHEMA)
        .unwrap();
    owner
        .execute(
            "INSERT INTO logging_installation VALUES(1,'site','store-1','tenant','project')",
            [],
        )
        .unwrap();
    for (name, realm) in [
        ("administrator", "management"),
        ("service", "management-service"),
        ("agent", "agent"),
    ] {
        db.execute("INSERT INTO principals VALUES(?,?,1)", (name, realm))
            .unwrap();
        let opaque = format!("secret-canary-for-{name}-credential-only");
        common::credential(&root.join(name), opaque.as_bytes()).unwrap();
        db.execute(
            "INSERT INTO credentials VALUES(?,?,0,4102444800,0)",
            (Digest::of_bytes(opaque.as_bytes()).as_str(), name),
        )
        .unwrap();
    }
    let call = |credential: &str, req: &Value, generation: &str, html: bool| {
        let mut child = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"))
            .arg("settings")
            .arg(&management)
            .arg(root.join(credential))
            .args(html.then_some("--html"))
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
            .env("WRIT_INSTALLATION_SETTINGS_DB", &settings)
            .env("WRIT_INSTALLATION_ID", "site")
            .env("WRIT_INSTALLATION_SETTINGS_GENERATION", generation)
            .stdin(Stdio::piped())
            .stderr(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(req.to_string().as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let inspect = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":"project"},"operation":"admin.logging.inspect","component":"settings","installation":"site"});
    let response = |req: &Value| -> Value {
        serde_json::from_slice(&call("administrator", req, "store-1", false).stdout).unwrap()
    };
    let count = |table: &str| {
        owner
            .query_row(&format!("SELECT count(*) FROM {table}"), [], |r| {
                r.get::<_, i64>(0)
            })
            .unwrap()
    };
    db.execute(
        "INSERT INTO scoped_grants VALUES('administrator','tenant','project','publisher')",
        [],
    )
    .unwrap();
    assert_eq!(response(&inspect)["ok"], false);
    db.execute(
        "INSERT INTO installation_admins VALUES('elsewhere','tenant','project','administrator')",
        [],
    )
    .unwrap();
    assert_eq!(response(&inspect)["ok"], false);
    db.execute(
        "INSERT INTO installation_admins VALUES('site','tenant','project','administrator')",
        [],
    )
    .unwrap();
    assert!(db
        .execute(
            "INSERT INTO installation_admins VALUES('site','tenant','project','service')",
            []
        )
        .is_err());
    for principal in ["agent", "service"] {
        assert!(!call(principal, &inspect, "store-1", false).status.success());
    }
    let mut other = inspect.clone();
    other["scope"]["project"] = json!("other");
    assert_eq!(response(&other)["ok"], false);
    assert!(!call("administrator", &inspect, "wrong-generation", false)
        .status
        .success());
    assert_eq!(response(&inspect)["result"]["configuration"]["revision"], 0);
    let mut change = inspect.clone();
    for (name, value) in [
        ("operation", json!("admin.logging.configure")),
        ("expected_revision", json!(0)),
        ("preview", json!(true)),
        ("level", json!("info")),
        ("sink", json!("local-journal")),
    ] {
        change[name] = value;
    }
    let mut invalid = change.clone();
    invalid["component"] = json!("security-audit");
    assert_eq!(response(&invalid)["ok"], false);
    invalid = change.clone();
    invalid["sink"] = json!("/tmp/secret-canary-path");
    assert_eq!(response(&invalid)["ok"], false);
    let preview = response(&change);
    assert_eq!(preview["result"]["proposed"]["sink"], "local-journal");
    assert!(
        String::from_utf8(call("administrator", &change, "store-1", true).stdout)
            .unwrap()
            .contains("Proposed sink")
    );
    assert_eq!(count("logging_versions"), 0);
    change["preview"] = json!(false);
    change["preview_digest"] = preview["result"]["preview_digest"].clone();
    change["idempotency_key"] = json!("update-settings");
    invalid = change.clone();
    invalid["level"] = json!("error");
    assert_eq!(response(&invalid)["ok"], false);
    owner.execute_batch("CREATE TRIGGER reject_audit BEFORE INSERT ON logging_versions BEGIN SELECT RAISE(ABORT,'audit unavailable'); END;").unwrap();
    assert_eq!(response(&change)["ok"], false);
    assert_eq!(count("logging_versions"), 0);
    assert_eq!(count("component_log"), 0);
    owner.execute_batch("DROP TRIGGER reject_audit").unwrap();
    let receipt = response(&change);
    assert_eq!(receipt["result"]["configuration"]["revision"], 1);
    assert_eq!(response(&change), receipt);
    assert_eq!(count("logging_versions"), 1);
    assert!(count("component_log") >= 2);
    let log: (String, String, String) = owner
        .query_row(
            "SELECT component,level,result FROM component_log ORDER BY seq DESC LIMIT 1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .unwrap();
    assert_eq!(log, ("settings".into(), "info".into(), "completed".into()));
    let mut next = change.clone();
    next["expected_revision"] = json!(1);
    next["preview"] = json!(true);
    next["sink"] = json!("stderr");
    next.as_object_mut().unwrap().remove("idempotency_key");
    next.as_object_mut().unwrap().remove("preview_digest");
    let digest = response(&next)["result"]["preview_digest"].clone();
    next["preview"] = json!(false);
    next["preview_digest"] = digest;
    next["idempotency_key"] = json!("stderr-settings");
    let output = call("administrator", &next, "store-1", false);
    assert!(output.status.success());
    assert_eq!(
        String::from_utf8(output.stderr).unwrap(),
        "writ component=settings level=info result=completed\n"
    );
    assert_eq!(response(&change), receipt);
    assert_eq!(count("logging_versions"), 2);
    let (first,previous):(String,String)=owner.query_row("SELECT a.entry_digest,b.previous_digest FROM logging_versions a JOIN logging_versions b ON a.seq=1 AND b.seq=2",[],|r|Ok((r.get(0)?,r.get(1)?))).unwrap();
    assert_eq!(first, previous);
    assert_eq!(receipt["result"]["audit_record"], first);
    assert!(owner.execute("DELETE FROM logging_versions", []).is_err());
    // Exercise a distinct installed component using its own configured sink.
    let mut audit_setting = change.clone();
    audit_setting["component"] = json!("access-review");
    audit_setting["preview"] = json!(true);
    audit_setting
        .as_object_mut()
        .unwrap()
        .remove("idempotency_key");
    audit_setting
        .as_object_mut()
        .unwrap()
        .remove("preview_digest");
    let digest = response(&audit_setting)["result"]["preview_digest"].clone();
    audit_setting["preview"] = json!(false);
    audit_setting["preview_digest"] = digest;
    audit_setting["idempotency_key"] = json!("audit-diagnostics");
    assert_eq!(response(&audit_setting)["ok"], true);
    db.execute(
        "INSERT INTO scoped_grants VALUES('administrator','tenant','project','security-auditor')",
        [],
    )
    .unwrap();
    let mut audit = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"))
        .arg("audit")
        .arg(&management)
        .arg(root.join("administrator"))
        .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
        .env("WRIT_INSTALLATION_SETTINGS_DB", &settings)
        .env("WRIT_INSTALLATION_ID", "site")
        .env("WRIT_INSTALLATION_SETTINGS_GENERATION", "store-1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    audit.stdin.take().unwrap().write_all(br#"{"version":"/manage/v1","scope":{"tenant":"tenant","project":"project"},"operation":"identity.grant-history"}"#).unwrap();
    let exported = audit.wait_with_output().unwrap();
    assert!(exported.status.success(), "{:?}", exported.stdout);
    assert!(String::from_utf8(exported.stdout)
        .unwrap()
        .contains("installation-admin"));
    let logged=owner.query_row("SELECT count(*) FROM component_log WHERE component='access-review' AND level='info' AND result='completed'",[],|r|r.get::<_,i64>(0)).unwrap();
    assert_eq!(logged, 1);
    owner.execute_batch("DROP TABLE component_log").unwrap();
    let mut missing_sink = change.clone();
    missing_sink["expected_revision"] = json!(2);
    missing_sink["preview"] = json!(true);
    missing_sink
        .as_object_mut()
        .unwrap()
        .remove("preview_digest");
    missing_sink
        .as_object_mut()
        .unwrap()
        .remove("idempotency_key");
    let reviewed = response(&missing_sink)["result"]["preview_digest"].clone();
    missing_sink["preview"] = json!(false);
    missing_sink["preview_digest"] = reviewed;
    missing_sink["idempotency_key"] = json!("unavailable-log-sink");
    assert_eq!(
        response(&missing_sink)["result"]["configuration"]["revision"],
        3
    );
    // The final operational log write failed; the configuration audit and exact receipt committed.
    assert_eq!(response(&missing_sink)["ok"], true);
    assert_eq!(response(&change), receipt);
    let review = root.join("review");
    fs::create_dir(&review).unwrap();
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(&review, fs::Permissions::from_mode(0o700)).unwrap();
    let roster = |archive: &str| {
        let file = review.join(archive);
        let command = |verb: &str| {
            let mut process = Command::new("python3");
            process
                .args([
                    "-B",
                    concat!(env!("CARGO_MANIFEST_DIR"), "/../access_review.py"),
                    verb,
                ])
                .arg(&file)
                .args(["--tenant", "tenant", "--project", "project"])
                .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity);
            process
        };
        let export = command("export")
            .args([
                "--manage",
                env!("CARGO_BIN_EXE_writ-manage-local"),
                "--management-db",
            ])
            .arg(&management)
            .arg("--credential")
            .arg(root.join("administrator"))
            .output()
            .unwrap();
        assert!(export.status.success(), "{:?}", export.stderr);
        let hash = String::from_utf8(export.stdout).unwrap();
        let displayed = command("assignments")
            .args(["--sha256", hash.trim()])
            .output()
            .unwrap();
        assert!(displayed.status.success(), "{:?}", displayed.stderr);
        let rows: Vec<Value> = String::from_utf8(displayed.stdout)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(rows[0]["contract"], "writ-access-review-assignments/2");
        assert!(rows
            .iter()
            .any(|row| row["role"] == "security-auditor" && row.get("installation").is_none()));
        rows.iter()
            .filter(|row| row["role"] == "installation-admin")
            .map(|row| row["installation"].as_str().unwrap().to_owned())
            .collect::<Vec<_>>()
    };
    assert_eq!(roster("before.jsonl"), ["elsewhere", "site"]);
    db.execute(
        "DELETE FROM installation_admins WHERE installation='site'",
        [],
    )
    .unwrap();
    assert_eq!(response(&change)["ok"], false);
    assert_eq!(count("logging_versions"), 4);
    assert_eq!(roster("after.jsonl"), ["elsewhere"]);
    fs::remove_dir_all(root).unwrap();
}
