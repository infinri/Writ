#![allow(clippy::unwrap_used)]

mod common;
use rusqlite::Connection;
use std::{
    io::Write,
    path::Path,
    process::{Command, Stdio},
};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::identity::CATALOG_SCHEMA;

#[test]
fn scoped_steward_archives_and_restores_with_current_evidence_and_idempotent_receipts() {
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
    let program = env!("CARGO_BIN_EXE_writ-manage-local");
    let store = root.join("management.db");
    writ_policy_management_lab::Store::create(&store).unwrap();
    let identity = root.join("identity.db");
    let db = Connection::open(&identity).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    let token = b"12345678901234567890123456789012";
    let credential = root.join("credential");
    common::credential(&credential, token).unwrap();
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
    let raw = |project: &str, fields: &str, html: bool| {
        let request = format!(
            r#"{{"version":"/manage/v1","scope":{{"tenant":"tenant","project":"{project}"}},{fields}}}"#
        );
        let mut child = Command::new(program)
            .arg("memory")
            .arg(&store)
            .arg(&credential)
            .args(html.then_some("--html"))
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity)
            .env("WRIT_RECALL_PYTHON", python)
            .env("WRIT_RECALL_MODULES", &modules)
            .env("WRIT_RECALL_DB", &database)
            .env("WRIT_RECALL_EVIDENCE_CATALOG", root.join("evidence"))
            .env("WRIT_RECALL_EVIDENCE_ADMISSION", root.join("admission"))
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
        child.wait_with_output().unwrap()
    };
    let call = |project: &str, fields: &str| {
        let output = raw(project, fields, false);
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
    for fields in [inspect, r#""operation":"memory.list","limit":1"#] {
        let html = raw("project", fields, true);
        assert!(html.status.success());
        let page = String::from_utf8(html.stdout).unwrap();
        assert!(page.contains("25.00%"));
        assert!(page.contains("Retained until"));
        assert!(!page.contains("sensitive"));
    }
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
    {
        let preview = r#""operation":"memory.archive","preview":true,"memory_id":"memory""#;
        assert_eq!(
            call("project", preview).get("ok"),
            Some(&Value::Bool(false))
        );
        db.execute(
            "INSERT INTO memory_stewards VALUES ('alice','tenant','project')",
            [],
        )
        .unwrap();
        let show = |fields: &str, phrase: &str| {
            let output = raw("project", fields, true);
            assert!(output.status.success());
            let page = String::from_utf8(output.stdout).unwrap();
            assert!(page.contains("awaiting confirmation"));
            assert!(page.contains(&format!("<code>{phrase} memory</code>")));
        };
        show(preview, "archive");
        let shown = call("project", preview);
        let impact = shown.get("result").unwrap();
        assert_eq!(impact.get("head_revision"), Some(&Value::Int(1)));
        assert_eq!(
            impact.get("source_id").and_then(Value::as_str),
            Some("source")
        );
        let commit = |verb: &str, revision, key| {
            format!(
                r#""operation":"memory.{verb}","memory_id":"memory","preview":false,"confirmation":"{verb} memory","expected_revision":{revision},"head_revision":1,"evidence_sha256":"sha256:{}","idempotency_key":"{key}""#,
                "a".repeat(64)
            )
        };
        let archive = commit("archive", 1, "hide");
        assert!(!raw("project", &archive, true).status.success());
        let archived = call("project", &archive);
        assert_eq!(
            archived.get("result").unwrap().get("committed_revision"),
            Some(&Value::Int(2))
        );
        assert_eq!(
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory"),
            Some(&Value::Null)
        );
        show(&preview.replace("archive", "restore"), "restore");
        let restore = commit("restore", 2, "show");
        assert_eq!(
            call(
                "project",
                &restore.replace(&"a".repeat(64), &"b".repeat(64))
            )
            .get("ok"),
            Some(&Value::Bool(false))
        );
        assert_eq!(
            call("project", &restore)
                .get("result")
                .unwrap()
                .get("committed_revision"),
            Some(&Value::Int(3))
        );
        assert_eq!(call("project", &archive), archived);
        assert_eq!(
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory"),
            Some(metadata)
        );
        show(&preview.replace("archive", "delete"), "delete");
        let scheduled = call("project", &commit("delete", 3, "pending"));
        assert_eq!(
            scheduled.get("result").unwrap().get("committed_revision"),
            Some(&Value::Int(4))
        );
        assert_eq!(
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory"),
            Some(&Value::Null)
        );
        let early = commit("finalize_delete", 4, "early")
            .replace("finalize_delete memory", "permanently delete memory");
        assert_eq!(call("project", &early).get("ok"), Some(&Value::Bool(false)));
        show(&preview.replace("archive", "undo_delete"), "undo delete");
        let early_final = raw(
            "project",
            &preview.replace("archive", "finalize_delete"),
            true,
        );
        assert!(!early_final.status.success());
        let undo =
            commit("undo_delete", 4, "undo").replace("undo_delete memory", "undo delete memory");
        assert_eq!(
            call("project", &undo)
                .get("result")
                .unwrap()
                .get("committed_revision"),
            Some(&Value::Int(5))
        );
        assert_eq!(
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory"),
            Some(metadata)
        );
        let evidence_bytes = b"independently observed source";
        let evidence = Digest::of_bytes(evidence_bytes);
        let catalog_dir = root.join("evidence");
        let admission_dir = root.join("admission");
        std::fs::create_dir(&catalog_dir).unwrap();
        std::fs::create_dir(&admission_dir).unwrap();
        let scope = evidence_catalog::Scope {
            tenant: "tenant",
            project: "project",
        };
        let catalog = evidence_catalog::DurableCatalog::create(&catalog_dir, 65536).unwrap();
        let (_, generation) = catalog
            .record_and_refresh(
                0,
                scope,
                None,
                vec![(
                    evidence_bytes.to_vec(),
                    evidence_catalog::Observation {
                        source_ref: "source-b".into(),
                        observed_at_unix_secs: 2,
                    },
                )],
                &[evidence.as_str()],
            )
            .unwrap();
        let snapshot = catalog.snapshot().unwrap();
        let pin = evidence_catalog::ReadPin {
            checkpoint_revision: snapshot.revision(),
            checkpoint_digest: snapshot.checkpoint_digest(),
            scope,
            generation,
        };
        let catalog_authority =
            evidence_catalog::PromotionCatalog::open(&catalog_dir, &admission_dir).unwrap();
        catalog_authority.admit(None, pin).unwrap();
        let replacement = "new accurate observation";
        let content = Digest::of_bytes(replacement.as_bytes());
        let successor = format!(
            r#"{{"consent":{{"scope":{{"tenant":"tenant","project":"project"}},"consent_id":"renewed-consent","subject_id":"subject","memory_id":"memory","revision":2,"evidence":{{"source_id":"source-b","evidence_sha256":"{}","observed_at":2}},"content_sha256":"{}","granted_at":2,"expires_at":4102444800,"confidence_basis_points":8750}},"retained_until":4102444800,"text":"{replacement}"}}"#,
            evidence.as_str(),
            content.hex()
        );
        let input = writ_neo4j::CorrectionRequest {
            memory_id: "memory",
            admission_id: "admission-a",
            candidate: &successor,
        };
        let preview = format!(
            r#""operation":"memory.correct","preview":true,"memory_id":"memory","admission_id":"admission-a","successor":{successor}"#
        );
        let correction = format!(
            r#"{}, "admission_id":"admission-a","successor":{successor}"#,
            commit("correct", 5, "correct-a")
        );
        let importer = writ_neo4j::SqliteAuthorityWriter::new(
            &database,
            writ_neo4j::Scope {
                tenant: "tenant".into(),
                project: "project".into(),
            },
            "generation".into(),
            65536,
        )
        .unwrap();
        assert_eq!(
            call("project", &preview).get("ok"),
            Some(&Value::Bool(false))
        );
        importer.admit_correction(5, &input, 2).unwrap();
        assert_eq!(
            call("project", &preview.replace("8750", "9000")).get("ok"),
            Some(&Value::Bool(false))
        );
        assert_eq!(
            call("project", &preview.replace("source-b", "source-c")).get("ok"),
            Some(&Value::Bool(false))
        );
        assert_eq!(
            call("project", &preview)
                .get("result")
                .unwrap()
                .get("successor_revision"),
            Some(&Value::Int(2))
        );
        show(&preview, "correct");
        let corrected = call("project", &correction);
        assert_eq!(
            corrected.get("result").unwrap().get("committed_revision"),
            Some(&Value::Int(6))
        );
        assert_eq!(call("project", &correction), corrected);
        let visible = call("project", inspect);
        let head = visible.get("result").unwrap().get("memory").unwrap();
        assert_eq!(head.get("revision"), Some(&Value::Int(2)));
        assert_eq!(
            head.get("supersedes").unwrap().get("revision"),
            Some(&Value::Int(1))
        );
        assert_eq!(
            head.get("confidence").unwrap().get("basis_points"),
            Some(&Value::Int(8750))
        );
        let rewrite = Command::new(python).args(["-I", "-B", "-c", r#"
import sys
sys.path.insert(0,sys.argv[1])
from hashlib import sha256
from durable_recall import SQLiteRecall
from recall_fixture import Consent, Memory, Provenance, Scope
scope = Scope('tenant','project')
origin = Provenance('source', 'sha256:' + 'a' * 64, 1)
consent = Consent(scope, 'separate-consent', 'subject', 'other', 1, origin, sha256(b'other').hexdigest(), 1, 4102444800)
SQLiteRecall(sys.argv[2],scope,'generation').reconcile(6, [Memory(consent, 'other', 4102444800)])
"#]).arg(&modules).arg(&database).status().unwrap();
        assert!(rewrite.success());
        let page = call("project", r#""operation":"memory.list","limit":1"#);
        assert_eq!(
            page.get("result").unwrap().get("memories"),
            Some(&Value::Arr(vec![head.clone()]))
        );
        // First advance the retention watermark. A withdrawal arriving later
        // with an earlier effective date produces the same still-stored shape
        // as a legacy sweep which only knew the explicit retention deadline.
        let old_sweep = importer.preview_retention(4).unwrap();
        importer.apply_cleanup(&old_sweep, "prior-sweep").unwrap();
        importer
            .withdraw_correction(8, &input, "withdraw-published", 3)
            .unwrap();
        assert_eq!(
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory"),
            Some(&Value::Null)
        );
        // The same durable retention worker also consumes withdrawn consent.
        // This successor's explicit storage deadline remains in 2100.
        let sweep = importer.preview_retention(4).unwrap();
        let swept = importer.apply_cleanup(&sweep, "sweep-withdrawn").unwrap();
        assert_eq!(
            importer.apply_cleanup(&sweep, "sweep-withdrawn"),
            Ok(swept.clone())
        );
        assert_eq!(
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory"),
            Some(&Value::Null)
        );
        // An unadmitted catalog revision cannot satisfy a use-time M7 evidence check, including on receipt discovery.
        catalog
            .refresh_generation(snapshot.revision(), scope, Some(generation), &[])
            .unwrap();
        assert_eq!(
            call("project", &correction).get("ok"),
            Some(&Value::Bool(false))
        );
        // The authority already owns this synthetic pending deletion. Its
        // seven-day window predates the live service clock, so the real CLI
        // can review an eligible finalization without overriding that clock.
        let evidence = format!("sha256:{}", "a".repeat(64));
        let scheduled = importer
            .remove_memory(
                &writ_neo4j::RemovalRequest {
                    step: writ_neo4j::RemovalStep::Schedule,
                    memory_id: "other",
                    expected_revision: swept.binding.revision,
                    head_revision: 1,
                    evidence_sha256: &evidence,
                },
                "alice",
                "older-removal",
                &|| Ok(10),
            )
            .unwrap();
        let final_preview =
            r#""operation":"memory.finalize_delete","preview":true,"memory_id":"other""#;
        let final_page = raw("project", final_preview, true);
        assert!(final_page.status.success());
        let page = String::from_utf8(final_page.stdout).unwrap();
        assert!(page.contains("<code>permanently delete other</code>"));
        assert!(page.contains("Incident relationships") && page.contains("Stored revisions"));
        let finalize = format!(
            r#""operation":"memory.finalize_delete","preview":false,"memory_id":"other","confirmation":"permanently delete other","expected_revision":{},"head_revision":1,"evidence_sha256":"{evidence}","idempotency_key":"final-other""#,
            scheduled.binding.revision
        );
        assert!(!raw("project", &finalize, true).status.success());
        let receipt = call("project", &finalize);
        assert_eq!(receipt.get("ok"), Some(&Value::Bool(true)));
        assert_eq!(call("project", &finalize), receipt);
        db.execute("DELETE FROM memory_stewards", []).unwrap();
        assert_eq!(
            call("project", &archive).get("ok"),
            Some(&Value::Bool(false))
        );
        let sqlite = Connection::open(&database).unwrap();
        let raw: String = sqlite
            .query_row("SELECT state FROM recall_state", [], |row| row.get(0))
            .unwrap();
        assert!(!raw.contains(replacement));
        let image = json::parse(raw.as_bytes()).unwrap();
        let Value::Arr(corrections) = image.get("correction_history").unwrap() else {
            unreachable!()
        };
        assert_eq!(corrections.len(), 1);
        assert!(image.get("memories").is_none());
        let Value::Arr(history) = image.get("visibility_history").unwrap() else {
            unreachable!()
        };
        assert_eq!(history.len(), 2);
        assert_eq!(
            history[0].get("actor").and_then(Value::as_str),
            Some("alice")
        );
    }
    drop(db);
    std::fs::remove_dir_all(root).unwrap();
}
