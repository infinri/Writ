#![allow(clippy::unwrap_used)]

mod common;
use rusqlite::Connection;
use std::{
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};
use writ_kernel::json::{self, Digest, Value};
use writ_policy_management_lab::identity::CATALOG_SCHEMA;

#[test]
fn scoped_steward_archives_and_restores_with_current_evidence_and_idempotent_receipts() {
    let root = std::env::temp_dir().join(format!("writ-memory-reader-{}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    let delivery = std::env::var_os("WRIT_TEST_NATIVE_DELIVERY").map(PathBuf::from);
    let (modules, program, interpreter_path) = match &delivery {
        Some(root) => (
            root.join("m8"),
            root.join("bin/writ-manage-local"),
            "/usr/bin/python3",
        ),
        None => (
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../../m8"),
            PathBuf::from(env!("CARGO_BIN_EXE_writ-manage-local")),
            "python3",
        ),
    };
    let modules = modules.canonicalize().unwrap();
    let mut python = Command::new(interpreter_path);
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
    let session_limit = std::cell::Cell::new("3600");
    let authenticated = |credential: &Path,
                         tenant: &str,
                         project: &str,
                         fields: &str,
                         html: bool| {
        let request = format!(
            r#"{{"version":"/manage/v1","scope":{{"tenant":"{tenant}","project":"{project}"}},{fields}}}"#
        );
        let paired = !html
            && fields.contains(r#""preview":false"#)
            && (fields.contains(r#""operation":"memory.correct""#)
                || fields.contains(r#""operation":"memory.finalize_delete""#));
        let capture = html
            && std::env::var_os("WRIT_TEST_SCREEN_DIR").is_some()
            && fields.contains(r#""preview":true"#)
            && ["memory.capture", "memory.correct", "memory.finalize_delete"]
                .iter()
                .any(|op| fields.contains(&format!(r#""operation":"{op}""#)));
        let mut command = if paired || capture {
            let mut c = Command::new(python);
            c.args(["-I", "-B"])
                .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/paired_cli.py"));
            if capture {
                c.arg("--screen");
            }
            c.arg(&program);
            c
        } else {
            Command::new(&program)
        };
        let mut child = command
            .arg("memory")
            .arg(&store)
            .arg(credential)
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
            .env(
                "WRIT_RECALL_SESSION_NOTE_LIMIT_SECONDS",
                session_limit.get(),
            )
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
    let raw = |project: &str, fields: &str, html: bool| {
        authenticated(&credential, "tenant", project, fields, html)
    };
    let receipt_read = |committed: &str| {
        committed.replacen(
            r#""operation":"#,
            r#""operation":"memory.receipt","action":"#,
            1,
        )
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
        let lookup = receipt_read(&archive);
        let missing = call("project", &lookup);
        assert_eq!(missing.get("ok"), Some(&Value::Bool(false)));
        let archived = call("project", &archive);
        let found = call("project", &lookup);
        assert_eq!(
            found.get("result").unwrap().get("receipt"),
            archived.get("result")
        );
        let rendered = raw("project", &lookup, true);
        assert!(rendered.status.success());
        let rendered = String::from_utf8(rendered.stdout).unwrap();
        assert!(
            rendered.contains("Memory operation receipt")
                && rendered.contains("Request fingerprint")
        );
        assert!(!rendered.contains("sensitive"));
        let unknown = lookup.replace(r#""hide""#, r#""absent""#);
        assert_eq!(call("project", &unknown), missing);
        assert_eq!(call("other", &lookup), call("other", &unknown));
        db.execute(
            "INSERT INTO memory_stewards VALUES ('alice','neighbor','project')",
            [],
        )
        .unwrap();
        let foreign_tenant =
            |fields| authenticated(&credential, "neighbor", "project", fields, false);
        let foreign = foreign_tenant(&lookup);
        assert!(!foreign.status.success());
        assert_eq!(foreign.stdout, foreign_tenant(&unknown).stdout);
        let bob = root.join("bob");
        let other_token = b"different-human-token-012345678901234567";
        common::credential(&bob, other_token).unwrap();
        db.execute_batch(
            "INSERT INTO principals VALUES('bob','management',1);
            INSERT INTO memory_stewards VALUES('bob','tenant','project');",
        )
        .unwrap();
        db.execute(
            "INSERT INTO credentials VALUES(?,'bob',0,4102444800,0)",
            [Digest::of_bytes(other_token).as_str()],
        )
        .unwrap();
        let other = authenticated(&bob, "tenant", "project", &lookup, false);
        assert!(!other.status.success());
        assert_eq!(
            other.stdout,
            authenticated(&bob, "tenant", "project", &unknown, false).stdout
        );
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
        assert_eq!(call("project", &lookup), found);
        db.execute("DELETE FROM memory_stewards WHERE subject='alice'", [])
            .unwrap();
        assert_eq!(call("project", &lookup), call("project", &unknown));
        assert_eq!(
            call("project", &lookup).get("ok"),
            Some(&Value::Bool(false))
        );
        db.execute(
            "INSERT INTO memory_stewards VALUES('alice','tenant','project')",
            [],
        )
        .unwrap();
        assert_eq!(
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory"),
            Some(metadata)
        );
        show(&preview.replace("archive", "delete"), "delete");
        let schedule = commit("delete", 3, "pending");
        let scheduled = call("project", &schedule);
        assert_eq!(
            call("project", &receipt_read(&schedule))
                .get("result")
                .unwrap()
                .get("receipt"),
            scheduled.get("result")
        );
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
        assert_eq!(
            call("project", &receipt_read(&early)).get("ok"),
            Some(&Value::Bool(false))
        );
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
        .unwrap()
        .with_session_note_limit(std::num::NonZeroU32::new(3600).unwrap());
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
            call("project", &receipt_read(&correction))
                .get("result")
                .unwrap()
                .get("receipt"),
            corrected.get("result")
        );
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
        let image_text: String = sqlite
            .query_row("SELECT state FROM recall_state", [], |row| row.get(0))
            .unwrap();
        assert!(!image_text.contains(replacement));
        let image = json::parse(image_text.as_bytes()).unwrap();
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
        // First revisions are independently consented by the import owner. The
        // steward can publish only the exact documents and citations in the active catalog.
        let evidence = Digest::of_bytes(evidence_bytes);
        let decision = serde_json::json!({
            "kind":"decision", "rationale":"Use the independently inspected material",
            "affected_artifacts":["design.md"], "reported_approval":"approved", "evidence":[evidence.as_str()]
        }).to_string();
        let experience = serde_json::json!({
            "kind":"experience", "observation":"The test completed", "outcome":"The inspected check passed",
            "reported_by":"tool", "evidence":[evidence.as_str()]
        }).to_string();
        let preference = serde_json::json!({"kind":"preference","subject_id":"subject","preference":"Prefer a short status update","evidence":[evidence.as_str()]}).to_string();
        let tool = serde_json::json!({"kind":"tool_outcome","tool":"build","outcome":"completed","evidence":[evidence.as_str()]}).to_string();
        let observation = serde_json::json!({"kind":"evidence_observation","observation":"May be incomplete","reported_by":"user","evidence":[evidence.as_str()]}).to_string();
        let constraint = serde_json::json!({"kind":"architecture_constraint","owner":"maintainer","version":"1","constraint":"Use the reviewed interface","evidence":[evidence.as_str()]}).to_string();
        let note = serde_json::json!({"kind":"session_note","session_id":"active-session","note":"Follow up during this session","evidence":[evidence.as_str()]}).to_string();
        let note_observed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs() as i64;
        let observed = |kind: &str| {
            if kind == "session_note" {
                note_observed
            } else {
                20
            }
        };
        let missing = serde_json::json!({
            "kind":"experience", "observation":"Unpublished reference", "outcome":"Reported without source",
            "reported_by":"user", "evidence":[format!("sha256:{}", "f".repeat(64))]
        }).to_string();
        let import_origin = format!("import/{}", Digest::of_bytes(b"design import"));
        let origin = |id: &str| {
            if id == "design-choice" {
                import_origin.clone()
            } else {
                id.to_owned()
            }
        };
        let documents = [
            ("design-choice", "decision", &decision),
            ("check-result", "experience", &experience),
            ("user-preference", "preference", &preference),
            ("tool-result", "tool_outcome", &tool),
            ("evidence-note", "evidence_observation", &observation),
            ("design-constraint", "architecture_constraint", &constraint),
            ("session-summary", "session_note", &note),
            ("missing-citation", "experience", &missing),
        ];
        let mut entries = Vec::new();
        let mut manifest = vec![evidence.to_string()];
        for (id, kind, body) in documents {
            manifest.push(Digest::of_bytes(body.as_bytes()).to_string());
            entries.push((
                body.as_bytes().to_vec(),
                evidence_catalog::Observation {
                    source_ref: origin(id),
                    observed_at_unix_secs: observed(kind) as u64,
                },
            ));
        }
        let digests: Vec<_> = manifest.iter().map(String::as_str).collect();
        let previous_catalog = catalog.snapshot().unwrap();
        let (_, active) = catalog
            .record_and_refresh(
                previous_catalog.revision(),
                scope,
                previous_catalog.catalog().active_revision(scope).unwrap(),
                entries,
                &digests,
            )
            .unwrap();
        let published = catalog.snapshot().unwrap();
        catalog_authority
            .admit(
                Some(pin),
                evidence_catalog::ReadPin {
                    checkpoint_revision: published.revision(),
                    checkpoint_digest: published.checkpoint_digest(),
                    scope,
                    generation: active,
                },
            )
            .unwrap();
        let capture_scope = writ_neo4j::Scope {
            tenant: "tenant".into(),
            project: "project".into(),
        };
        let reader = writ_neo4j::SqliteAuthority::new(
            &database,
            capture_scope.clone(),
            "generation".into(),
            65536,
        )
        .unwrap();
        for (id, kind, body) in documents {
            let digest = Digest::of_bytes(body.as_bytes());
            let admission = format!("consent-admit-{id}");
            let at = observed(kind);
            let expires = if kind == "session_note" {
                at + 3600
            } else {
                4102444800
            };
            let mut record = serde_json::json!({
                "consent":{"scope":{"tenant":"tenant","project":"project"},"consent_id":format!("consent-{id}"),
                "subject_id":"subject","memory_id":id,"revision":1,"evidence":{"source_id":origin(id),"evidence_sha256":digest.to_string(),"observed_at":at},
                "content_sha256":digest.hex(),"granted_at":at,"expires_at":expires,"record_kind":kind},
                "retained_until":expires,"text":body
            });
            let class = match kind {
                "evidence_observation" => "low_confidence_inference",
                "tool_outcome" => "fact",
                _ => "claim",
            };
            if !matches!(kind, "decision" | "experience") {
                let assert_refused = |invalid: &serde_json::Value| {
                    let input = writ_neo4j::ConsentedMemory {
                        memory_id: id,
                        admission_id: &admission,
                        candidate: &invalid.to_string(),
                    };
                    assert!(importer.capture_evidence(&input).is_err(), "{invalid:?}");
                };
                assert_refused(&record);
                record["consent"]["knowledge_class"] = serde_json::json!(class);
                if kind == "evidence_observation" {
                    assert_refused(&record);
                    record["consent"]["confidence_basis_points"] = serde_json::json!(1000);
                }
                if kind == "session_note" {
                    let mut too_long = record.clone();
                    too_long["consent"]["expires_at"] = serde_json::json!(at + 3601);
                    let input = writ_neo4j::ConsentedMemory {
                        memory_id: id,
                        admission_id: &admission,
                        candidate: &too_long.to_string(),
                    };
                    let revision = reader.restore_checkpoint().unwrap().binding.revision;
                    assert!(importer.admit_capture(revision, &input, at).is_err());
                    let mut retained = record.clone();
                    retained["retained_until"] = serde_json::json!(expires + 1);
                    assert_refused(&retained);
                }
                if kind == "preference" {
                    let mut other_user = record.clone();
                    other_user["consent"]["subject_id"] = serde_json::json!("other-user");
                    assert_refused(&other_user);
                }
            }
            let candidate = record.to_string();
            let input = writ_neo4j::ConsentedMemory {
                memory_id: id,
                admission_id: &admission,
                candidate: &candidate,
            };
            let preview = format!(
                r#""operation":"memory.capture","preview":true,"memory_id":"{id}","admission_id":"{admission}","record":{candidate}"#
            );
            let revision = reader.restore_checkpoint().unwrap().binding.revision;
            assert_eq!(
                call("project", &preview).get("ok"),
                Some(&Value::Bool(false))
            );
            importer.admit_capture(revision, &input, at).unwrap();
            if kind == "decision" {
                assert_eq!(
                    call("project", &preview).get("ok"),
                    Some(&Value::Bool(false))
                );
                db.execute(
                    "INSERT INTO memory_stewards VALUES ('alice','tenant','project')",
                    [],
                )
                .unwrap();
            }
            assert_eq!(call("other", &preview).get("ok"), Some(&Value::Bool(false)));
            if id == "missing-citation" {
                assert_eq!(
                    call("project", &preview).get("ok"),
                    Some(&Value::Bool(false))
                );
                assert_eq!(
                    reader.restore_checkpoint().unwrap().binding.revision,
                    revision
                );
                importer
                    .withdraw_capture(revision, &input, "cancel-unused-consent", 21)
                    .unwrap();
                assert!(importer.preview_capture(&input, 22).is_err());
                continue;
            }
            if kind == "decision" {
                let checkpoint = reader.restore_checkpoint().unwrap();
                let calls = std::cell::Cell::new(0);
                let clock = || {
                    calls.set(calls.get() + 1);
                    Ok(if calls.get() == 3 { 4102444800 } else { 20 })
                };
                assert_eq!(
                    importer.capture_memory(
                        &input,
                        &writ_neo4j::HeadBinding {
                            expected_revision: revision,
                            head_revision: 0,
                            evidence_sha256: digest.as_str(),
                        },
                        "alice",
                        "expired-before-commit",
                        &clock
                    ),
                    Err(writ_neo4j::GraphError::Unauthorized)
                );
                assert_eq!(reader.restore_checkpoint().unwrap(), checkpoint);
            }
            if kind == "session_note" {
                session_limit.set("3599");
                assert_eq!(
                    call("project", &preview).get("ok"),
                    Some(&Value::Bool(false))
                );
                session_limit.set("3600");
            }
            let reviewed = call("project", &preview);
            assert_eq!(
                reviewed.get("result").and_then(|v| v.get("record_kind")),
                Some(&json::s(kind)),
                "{reviewed:?}"
            );
            assert!(raw("project", &preview, true).status.success());
            let commit = format!(
                r#""operation":"memory.capture","preview":false,"confirmation":"capture {id}","idempotency_key":"capture-{id}","expected_revision":{revision},"head_revision":0,"evidence_sha256":"{digest}","memory_id":"{id}","admission_id":"{admission}","record":{candidate}"#
            );
            let result = call("project", &commit);
            assert_eq!(
                result
                    .get("result")
                    .and_then(|v| v.get("committed_revision")),
                Some(&Value::Int(revision + 1)),
                "{result:?}"
            );
            assert_eq!(call("project", &commit), result);
            let lookup = receipt_read(&commit);
            assert_eq!(
                call("project", &lookup)
                    .get("result")
                    .unwrap()
                    .get("receipt"),
                result.get("result")
            );
            let pin = root.join("admission/promotion.pin");
            let held = root.join("admission/withheld");
            std::fs::rename(&pin, &held).unwrap();
            assert_eq!(
                call("project", &lookup).get("ok"),
                Some(&Value::Bool(false))
            );
            std::fs::rename(&held, &pin).unwrap();
            let inspect = format!(r#""operation":"memory.inspect","memory_id":"{id}""#);
            let detail = call("project", &inspect);
            let metadata = detail.get("result").unwrap().get("memory").unwrap();
            assert_eq!(metadata.get("record_kind"), Some(&json::s(kind)));
            assert_eq!(metadata.get("knowledge_class"), Some(&json::s(class)));
            let provenance = metadata.get("capture").unwrap();
            assert_eq!(provenance.get("actor"), Some(&json::s("alice")));
            assert_eq!(
                provenance.get("operation_id"),
                Some(&json::s(&format!("capture-{id}")))
            );
            assert_eq!(
                metadata.get("evidence_links"),
                Some(&Value::Arr(vec![json::s(evidence.as_str())]))
            );
            assert!(metadata.get("record").is_none());
            let graph = writ_neo4j::SqliteMetadataAuthority::new(
                &database,
                capture_scope.clone(),
                "generation".into(),
                65536,
            )
            .unwrap();
            use writ_neo4j::{AuthorityReadPort, AuthorityView};
            if kind == "session_note" {
                let mut successor = record.clone();
                successor["consent"]["revision"] = serde_json::json!(2);
                successor["consent"]["consent_id"] = serde_json::json!("session-note-revision");
                successor["consent"]["evidence"]["observed_at"] = serde_json::json!(at + 1);
                successor["consent"]["expires_at"] = serde_json::json!(expires + 1);
                let try_admit = |candidate: &serde_json::Value| {
                    let input = writ_neo4j::ConsentedMemory {
                        memory_id: id,
                        admission_id: "session-correction",
                        candidate: &candidate.to_string(),
                    };
                    importer.admit_correction(revision + 1, &input, at + 1)
                };
                assert!(try_admit(&successor).is_err());
                successor["consent"]["expires_at"] = serde_json::json!(expires);
                let mut other_session = successor.clone();
                let changed = body.replace("active-session", "different-session");
                let changed_digest = Digest::of_bytes(changed.as_bytes());
                other_session["text"] = serde_json::json!(changed);
                other_session["consent"]["content_sha256"] =
                    serde_json::json!(changed_digest.hex());
                other_session["consent"]["evidence"]["evidence_sha256"] =
                    serde_json::json!(changed_digest.as_str());
                assert!(try_admit(&other_session).is_err());
                assert!(try_admit(&successor).is_ok());
                let expired = graph.read_view(&capture_scope, expires).unwrap();
                assert!(expired.visible_memory(id).unwrap().is_none());
            }
            let view = graph.read_view(&capture_scope, at + 1).unwrap();
            assert_eq!(
                view.visible_memory(id).unwrap().unwrap().value["knowledge_class"],
                class
            );
            assert_eq!(
                view.visible_memory(id).unwrap().unwrap().value["record_kind"],
                kind
            );
            let page = raw("project", &inspect, true);
            assert!(
                page.status.success()
                    && String::from_utf8(page.stdout)
                        .unwrap()
                        .contains("Cited evidence")
            );
            if kind == "experience" {
                importer
                    .withdraw_capture(revision + 1, &input, "withdraw-observation", 22)
                    .unwrap();
                assert_eq!(
                    call("project", &inspect)
                        .get("result")
                        .unwrap()
                        .get("memory"),
                    Some(&Value::Null)
                );
            }
        }
        // Exercise the Recall consumer with the committed source-owner receipt contract.
        // Conventional input does not stand in for the source owner's purge or live graph verification.
        let policy = root.join("policy.sqlite");
        let source_db = Connection::open(&policy).unwrap();
        source_db.execute_batch("PRAGMA application_id=1464553521;
            CREATE TABLE knowledge_purge_receipts(tenant,project,purge_id,source_kind,source,prior_revision,prior_digest,checkpoint_revision,checkpoint_digest,generation,committed_at);
            CREATE TABLE knowledge_purge_members(tenant,project,purge_id,source_ref,digest,exclusive);").unwrap();
        let reconcile = |id: &str| {
            Command::new(python)
                .arg("-B")
                .arg(modules.join("reconcile_source.py"))
                .arg(&policy)
                .arg(&database)
                .args(["tenant", "project", "generation", "65536", id])
                .output()
                .unwrap()
        };
        let inspect = r#""operation":"memory.inspect","memory_id":"design-choice""#;
        let review = || {
            call("project", inspect)
                .get("result")
                .unwrap()
                .get("memory")
                .unwrap()
                .get("review_status")
                .cloned()
        };
        assert!(!reconcile("missing").status.success());
        let header = |id: &str| {
            source_db.execute("INSERT INTO knowledge_purge_receipts VALUES('tenant','project',?1,'legacy','cited-source',1,?2,2,?3,2,4102444700)",
                  [id,Digest::of_bytes(b"old").as_str(), Digest::of_bytes(b"new").as_str()]).unwrap()
        };
        header("shared");
        source_db.execute("INSERT INTO knowledge_purge_members VALUES('tenant','project','shared','cited-source',?1,0)", [evidence.as_str()]).unwrap();
        assert!(reconcile("shared").status.success());
        assert_eq!(review(), None);
        header("exclusive");
        source_db.execute("INSERT INTO knowledge_purge_members VALUES('tenant','project','exclusive','last-cited-source',?1,1)", [evidence.as_str()]).unwrap();
        let result = reconcile("exclusive");
        assert!(result.status.success(), "{:?}", result.stdout);
        assert_eq!(result.stdout, reconcile("exclusive").stdout);
        assert_eq!(review(), Some(json::s("needs_review")));
        let graph = writ_neo4j::SqliteMetadataAuthority::new(
            &database,
            capture_scope.clone(),
            "generation".into(),
            65536,
        )
        .unwrap();
        use writ_neo4j::{AuthorityReadPort, AuthorityView};
        let graph_after = graph.read_view(&capture_scope, 4102444701).unwrap();
        assert_eq!(
            graph_after
                .visible_memory("design-choice")
                .unwrap()
                .unwrap()
                .value["review_status"],
            "needs_review"
        );
        assert!(String::from_utf8(raw("project", inspect, true).stdout)
            .unwrap()
            .contains("needs_review"));
        let cleanup = importer.preview_retention(24).unwrap();
        importer
            .apply_cleanup(&cleanup, "capture-retention")
            .unwrap();
        let image_text: String = sqlite
            .query_row("SELECT state FROM recall_state", [], |row| row.get(0))
            .unwrap();
        assert!(!image_text.contains("The inspected check passed"));
        let image = json::parse(image_text.as_bytes()).unwrap();
        let audit = image.get("capture_history").unwrap().as_arr().unwrap();
        assert_eq!(audit.len(), 7);
        assert_eq!(audit[1].get("actor"), Some(&json::s("alice")));
        assert_eq!(
            audit[1].get("evidence"),
            Some(&json::s(Digest::of_bytes(experience.as_bytes()).as_str()))
        );
        assert_eq!(
            audit[1].get("operation_id"),
            Some(&json::s("capture-check-result"))
        );
        assert!(reader
            .read_operation_receipt("capture-check-result")
            .unwrap()
            .is_some());
    }
    drop(db);
    std::fs::remove_dir_all(root).unwrap();
}
