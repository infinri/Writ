#![cfg(feature = "fixtures")]
#![allow(clippy::unwrap_used)]

use rusqlite::{params, Connection};
use std::{
    io::Write,
    path::Path,
    process::{Command, Stdio},
};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::identity::CATALOG_SCHEMA;

#[test]
fn authenticated_cli_reads_visible_recall_and_refuses_wrong_role_realm_scope_and_revocation() {
    let root = std::env::temp_dir().join(format!("writ-memory-reader-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let modules = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../m8")
        .canonicalize()
        .unwrap();
    let mut python = Command::new("python3");
    let interpreter = python
        .args(["-c", "import sys; print(sys.executable)"])
        .output()
        .unwrap();
    assert!(interpreter.status.success());
    let python = String::from_utf8(interpreter.stdout).unwrap();
    let python = python.trim();
    let database = root.join("recall.db");
    let seed = Command::new(python).args(["-I", "-B", "-c", r#"
import sys
sys.path.insert(0,sys.argv[1])
from hashlib import sha256
from durable_recall import SQLiteRecall
from recall_fixture import Consent, Memory, Provenance, Scope
scope = Scope('tenant','project')
origin = Provenance('source', 'sha256:' + 'a' * 64, 1)
consent = Consent(scope, 'consent', 'subject', 'memory', 1, origin, sha256(b'sensitive').hexdigest(), 1, 4102444800, 2500)
SQLiteRecall.create(sys.argv[2], scope, 'generation').reconcile(0, [Memory(consent, 'sensitive', 4102444800)])
"#]).arg(&modules).arg(&database).status().unwrap();
    assert!(seed.success());
    let program = env!("CARGO_BIN_EXE_writ-manage-fixture");
    let store = root.join("management.db");
    assert!(Command::new(program)
        .arg("init")
        .arg(&store)
        .output()
        .unwrap()
        .status
        .success());
    let identity = root.join("identity.db");
    let db = Connection::open(&identity).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    let token = b"12345678901234567890123456789012";
    let credential = root.join("credential");
    std::fs::write(&credential, token).unwrap();
    db.execute("INSERT INTO principals VALUES ('alice','management',1)", [])
        .unwrap();
    db.execute(
        "INSERT INTO credentials VALUES (?,'alice',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();
    let grant = |role: &str| {
        db.execute(
            "INSERT INTO scoped_grants VALUES('alice','tenant','project',?)",
            [role],
        )
        .unwrap();
    };
    let call = |project: &str, fields: &str| {
        let request = format!(
            r#"{{"version":"/manage/v1","scope":{{"tenant":"tenant","project":"{project}"}},{fields}}}"#
        );
        let mut child = Command::new(program)
            .args(["authenticated", "v1-memory"])
            .arg(&store)
            .arg(&credential)
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
            .env("WRIT_RECALL_PYTHON", python)
            .env("WRIT_RECALL_MODULES", &modules)
            .env("WRIT_RECALL_DB", &database)
            .env("WRIT_RECALL_TENANT", "tenant")
            .env("WRIT_RECALL_PROJECT", "project")
            .env("WRIT_RECALL_GENERATION", "generation")
            .env("WRIT_RECALL_MAX_STATE_BYTES", "65536")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(request.as_bytes())
            .unwrap();
        let output = child.wait_with_output().unwrap();
        let value = json::parse(&output.stdout).unwrap();
        assert_eq!(
            output.status.success(),
            value.get("ok").and_then(Value::as_bool).unwrap()
        );
        assert!(!String::from_utf8_lossy(&output.stdout).contains("sensitive"));
        value
    };
    let inspect = r#""operation":"memory.inspect","memory_id":"memory""#;
    grant("publisher");
    assert_eq!(
        call("project", inspect).get("ok"),
        Some(&Value::Bool(false))
    );
    grant("viewer");
    let visible = call("project", inspect);
    let metadata = visible.get("result").unwrap().get("memory").unwrap();
    assert_eq!(
        metadata.get("confidence").unwrap().get("basis_points"),
        Some(&Value::Int(2500))
    );
    let page = call("project", r#""operation":"memory.list","limit":1"#);
    assert_eq!(
        page.get("result").unwrap().get("memories"),
        Some(&Value::Arr(vec![metadata.clone()]))
    );
    assert_eq!(call("other", inspect).get("ok"), Some(&Value::Bool(false)));
    // SQLite's default read lock timeout exceeds the management deadline.
    // While the owner holds an exclusive transaction, the read must release
    // its identity guard in time for a credential revocation to commit.
    let blocker = Connection::open(&database).unwrap();
    blocker.execute_batch("BEGIN EXCLUSIVE").unwrap();
    let started = std::time::Instant::now();
    assert_eq!(
        call("project", inspect).get("ok"),
        Some(&Value::Bool(false))
    );
    assert!(started.elapsed() < std::time::Duration::from_secs(5));
    db.execute("UPDATE credentials SET revoked=1", []).unwrap();
    blocker.execute_batch("ROLLBACK").unwrap();
    assert_eq!(
        call("project", inspect).get("ok"),
        Some(&Value::Bool(false))
    );
    db.execute("INSERT INTO principals VALUES ('agent','agent',1)", [])
        .unwrap();
    let agent = b"abcdefghijklmnopqrstuvwxyz123456";
    db.execute(
        "INSERT INTO credentials VALUES (?,'agent',0,4102444800,0)",
        params![Digest::of_bytes(agent).as_str()],
    )
    .unwrap();
    db.execute(
        "INSERT INTO scoped_grants VALUES('agent','tenant','project','viewer')",
        [],
    )
    .unwrap();
    std::fs::write(&credential, agent).unwrap();
    assert_eq!(
        call("project", inspect).get("ok"),
        Some(&Value::Bool(false))
    );
    drop(db);
    std::fs::remove_dir_all(root).unwrap();
}
