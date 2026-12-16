#![allow(clippy::unwrap_used)]
mod common;
use evidence_catalog::{DurableCatalog, Observation, Scope};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    os::unix::fs::{symlink, DirBuilderExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
};
use writ_kernel::json::Digest;
use writ_local_management::knowledge::POLICY_SCHEMA;
use writ_policy_management_lab::{identity::CATALOG_SCHEMA, Store};

struct Lab {
    root: PathBuf,
    policy: Connection,
    owner: Connection,
    stages: PathBuf,
    baseline: PathBuf,
}

impl Lab {
    fn new() -> Self {
        let root =
            std::env::temp_dir().join(format!("writ-curated-import-{}-{}", std::process::id(), {
                static NEXT: std::sync::atomic::AtomicUsize =
                    std::sync::atomic::AtomicUsize::new(0);
                NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
            }));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        let stages = root.join("stages");
        fs::DirBuilder::new().mode(0o700).create(&stages).unwrap();
        let baseline = root.join("base");
        fs::DirBuilder::new().mode(0o700).create(&baseline).unwrap();
        let cat = DurableCatalog::create(&baseline, 1024).unwrap();
        let original = Scope {
            tenant: "tenant",
            project: "project",
        };
        let other = Scope {
            tenant: "tenant",
            project: "other",
        };
        let observation = || Observation {
            source_ref: "previous".into(),
            observed_at_unix_secs: 100,
        };
        let p = b"previous public document";
        let f = b"foreign confidential material";
        cat.record_and_refresh(
            0,
            other,
            None,
            vec![(f.to_vec(), observation())],
            &[Digest::of_bytes(f).as_str()],
        )
        .unwrap();
        let (rev, gen) = cat
            .record_and_refresh(
                1,
                original,
                None,
                vec![(p.to_vec(), observation())],
                &[Digest::of_bytes(p).as_str()],
            )
            .unwrap();
        let snap = cat.snapshot().unwrap();
        let policy = Connection::open(root.join("knowledge.db")).unwrap();
        policy.execute_batch(POLICY_SCHEMA).unwrap();
        policy
            .execute(
                "INSERT INTO knowledge_publications VALUES ('tenant','project',?,?,?,?)",
                params![
                    Digest::of_bytes(b"policy").as_str(),
                    rev as i64,
                    snap.checkpoint_digest().as_str(),
                    gen as i64
                ],
            )
            .unwrap();
        policy
            .execute(
                "INSERT INTO knowledge_sources VALUES ('tenant','project','previous',100,100)",
                [],
            )
            .unwrap();
        let owner = Connection::open(root.join("identity.db")).unwrap();
        owner.execute_batch(CATALOG_SCHEMA).unwrap();
        Store::create(&root.join("management.db")).unwrap();
        let token = b"test-curator-token-012345678901234567";
        common::credential(&root.join("token"), token).unwrap();
        owner.execute_batch("INSERT INTO principals VALUES ('person','management',1); INSERT INTO scoped_grants VALUES ('person','tenant','project','viewer');").unwrap();
        owner
            .execute(
                "INSERT INTO credentials VALUES(?,'person',0,4102444800,0)",
                [Digest::of_bytes(token).as_str()],
            )
            .unwrap();
        Self {
            root,
            policy,
            owner,
            stages,
            baseline,
        }
    }
    fn configure(&self, cmd: &mut Command, catalog: &Path) {
        cmd.env("WRIT_MANAGEMENT_IDENTITY_DB", self.root.join("identity.db"))
            .env("WRIT_KNOWLEDGE_POLICY", self.root.join("knowledge.db"))
            .env("WRIT_KNOWLEDGE_STAGES", &self.stages)
            .env("WRIT_KNOWLEDGE_CATALOG", catalog);
    }
    fn request(
        &self,
        catalog: &Path,
        project: &str,
        op: &str,
        fields: Value,
        html: bool,
    ) -> std::process::Output {
        let mut request = json!({"version":"/manage/v1","scope":{"tenant":"tenant","project":project},"operation":op});
        request
            .as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"));
        self.configure(&mut cmd, catalog);
        let mut child = cmd
            .arg(if op == "control.search" {
                "search"
            } else if op.starts_with("knowledge.import.")
                || op.starts_with("knowledge.source.")
                || op.starts_with("knowledge.refresh.")
                || op.starts_with("knowledge.reindex.")
                || op.starts_with("knowledge.conflict.")
                || op == "knowledge.health"
            {
                "curate"
            } else {
                "knowledge"
            })
            .arg(self.root.join("management.db"))
            .arg(self.root.join("token"))
            .args(html.then_some("--html"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(request.to_string().as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    }
    fn api(&self, catalog: &Path, op: &str, fields: Value) -> Value {
        serde_json::from_slice(&self.request(catalog, "project", op, fields, false).stdout).unwrap()
    }
    fn upload(&self, path: &Path, source: &str, version: &str) -> std::process::Output {
        let mut cmd = Command::new("python3");
        self.configure(&mut cmd, &self.baseline);
        cmd.arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("../knowledge_import.py"))
            .arg(path)
            .args([
                "--source",
                source,
                "--version",
                version,
                "--tenant",
                "tenant",
                "--project",
                "project",
                "--management",
                env!("CARGO_BIN_EXE_writ-manage-local"),
            ])
            .arg("--management-db")
            .arg(self.root.join("management.db"))
            .arg("--credential")
            .arg(self.root.join("token"))
            .output()
            .unwrap()
    }
}
impl Drop for Lab {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.root).unwrap();
    }
}

#[test]
fn uploads_are_resumable_untrusted_and_retrievable_only_after_scoped_policy_admission() {
    let lab = Lab::new();
    let start = json!({"source":"cancelled","source_version":"first","kind":"document","expected_files":1,"expected_bytes":2,"expected_revision":0,"idempotency_key":"cancel-start","preview":false});
    assert_eq!(
        lab.api(&lab.baseline, "knowledge.import.start", start.clone())["ok"],
        false
    );
    lab.owner
        .execute(
            "INSERT INTO knowledge_curators VALUES ('person','tenant','project')",
            [],
        )
        .unwrap();
    let mut preview = start.clone();
    preview["preview"] = true.into();
    assert!(lab
        .request(
            &lab.baseline,
            "project",
            "knowledge.import.start",
            preview,
            true
        )
        .status
        .success());
    assert_eq!(
        lab.policy
            .query_row("SELECT count(*) FROM knowledge_import_jobs", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        0
    );
    let begun = lab.api(&lab.baseline, "knowledge.import.start", start);
    assert_eq!(begun["ok"], true, "{begun}");
    let cancel_job = &begun["result"]["job"]["job"];
    let finish =
        json!({"job":cancel_job,"idempotency_key":"early","expected_revision":1,"preview":false});
    assert_eq!(
        lab.api(&lab.baseline, "knowledge.import.finish", finish)["ok"],
        false
    );
    let mut chunk = json!({"job":cancel_job,"idempotency_key":"bad","expected_revision":1,"preview":false,"path":"../other.txt","file_bytes":2,"offset":0,"file_digest":Digest::of_bytes(b"xx").as_str(),"text":"zz"});
    assert_eq!(
        lab.api(&lab.baseline, "knowledge.import.upload", chunk.clone())["ok"],
        false
    );
    chunk["path"] = "bad.exe".into();
    assert_eq!(
        lab.api(&lab.baseline, "knowledge.import.upload", chunk.clone())["ok"],
        false
    );
    chunk["path"] = "valid.txt".into();
    assert_eq!(
        lab.api(&lab.baseline, "knowledge.import.upload", chunk.clone())["ok"],
        true
    );
    chunk["text"] = "xx".into();
    assert_eq!(
        lab.api(&lab.baseline, "knowledge.import.upload", chunk)["ok"],
        false
    );
    assert_eq!(lab.api(&lab.baseline,"knowledge.import.finish",json!({"job":cancel_job,"idempotency_key":"finish-bad","expected_revision":2,"preview":false}))["ok"],false);
    let failed = lab.api(
        &lab.baseline,
        "knowledge.health",
        json!({"class":"index_failures"}),
    );
    assert_eq!(
        failed["result"]["sections"]["index_failures"]["items"][0]["source"], "cancelled",
        "{failed}"
    );
    assert_eq!(
        failed["result"]["sections"]["index_failures"]["items"][0]["error"],
        "FILE_DIGEST_MISMATCH"
    );
    assert_eq!(lab.api(&lab.baseline,"knowledge.import.cancel",json!({"job":cancel_job,"idempotency_key":"cancel","expected_revision":2,"preview":false}))["result"]["job"]["state"],"cancelled");
    let document = lab.root.join("doc.md");
    fs::write(&document, "document import").unwrap();
    lab.policy.execute_batch("CREATE TRIGGER reject_finish BEFORE INSERT ON knowledge_import_audit WHEN NEW.operation='knowledge.import.finish'
        BEGIN SELECT RAISE(ABORT,'audit unavailable'); END;").unwrap();
    let failed = lab.upload(&document, "document", "edition-1");
    assert!(!failed.status.success());
    assert_eq!(
        lab.policy
            .query_row(
                "SELECT state FROM knowledge_import_jobs WHERE source='document'",
                [],
                |r| r.get::<_, String>(0)
            )
            .unwrap(),
        "uploading"
    );
    lab.policy
        .execute_batch("DROP TRIGGER reject_finish")
        .unwrap();
    let (pending, head): (String, i64) = lab
        .policy
        .query_row(
            "SELECT job,revision FROM knowledge_import_jobs WHERE source='document'",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap();
    let denied=lab.api(&lab.root.join("missing-base"),"knowledge.import.finish",json!({"job":pending,"idempotency_key":"mismatched","expected_revision":head,"preview":false}));
    assert_eq!(denied["ok"], false);
    let index_errors = lab.api(
        &lab.baseline,
        "knowledge.health",
        json!({"class":"index_failures"}),
    );
    let failure = &index_errors["result"]["sections"]["index_failures"]["items"][0];
    assert_eq!(failure["source"], "document");
    assert_eq!(failure["error"], "CHECKPOINT_IO");
    let doc = lab.upload(&document, "document", "edition-1");
    assert!(
        doc.status.success(),
        "{}",
        String::from_utf8_lossy(&doc.stderr)
    );
    let repo = lab.root.join("repo");
    fs::create_dir(&repo).unwrap();
    let text = "<em>needle recovered</em>";
    fs::write(repo.join("runbook.md"), text).unwrap();
    fs::write(repo.join("duplicate.txt"), text).unwrap();
    fs::write(repo.join("unicode.md"), format!("{}é", "x".repeat(4095))).unwrap();
    fs::write(repo.join("private.exe"), "not included").unwrap();
    symlink(&document, repo.join("link.md")).unwrap();
    let first = lab.upload(&repo, "Operations", "commit-1");
    assert!(
        first.status.success(),
        "{}",
        String::from_utf8_lossy(&first.stderr)
    );
    let receipt: Value = serde_json::from_slice(&first.stdout).unwrap();
    let job = &receipt["job"];
    assert_eq!(job["uploaded_files"], 3);
    assert_eq!(job["chunks"], 7);
    assert_eq!(job["max_chunk_bytes"], 1024);
    assert_eq!(job["state"], "indexed");
    let retry = lab.upload(&repo, "Operations", "commit-1");
    assert_eq!(retry.stdout, first.stdout);
    let result = &job["result"];
    let stage = lab.stages.join(result["slot"].as_str().unwrap());
    let staged = DurableCatalog::open(&stage).unwrap().snapshot().unwrap();
    assert!(staged
        .catalog()
        .active_revision(Scope {
            tenant: "tenant",
            project: "other"
        })
        .unwrap()
        .is_none());
    assert_eq!(result["admitted"], false);
    let waiting = lab.api(&lab.baseline, "knowledge.search", json!({"query":"needle"}));
    assert_eq!(waiting["result"]["matches"], json!([]));
    assert_eq!(
        lab.api(&stage, "knowledge.browse", json!({"limit":50}))["ok"],
        false
    );
    // The distinct publisher admits this exact candidate checkpoint, generation
    // and new source observation. The previous admitted source stays selected.
    lab.policy.execute("UPDATE knowledge_publications SET checkpoint_revision=?,checkpoint_digest=?,generation=?",
        params![result["checkpoint_revision"].as_str(),result["checkpoint_digest"].as_str(),result["generation"].as_str()]).unwrap();
    lab.policy
        .execute(
            "INSERT INTO knowledge_sources VALUES ('tenant','project',?,?,?)",
            params![
                result["source_ref"].as_str(),
                result["observed_at"].as_i64(),
                result["observed_at"].as_i64()
            ],
        )
        .unwrap();
    let hit = lab.api(&stage, "knowledge.search", json!({"query":"needle"}));
    assert_eq!(hit["result"]["matches"][0]["text"], text, "{hit}");
    assert_eq!(
        hit["result"]["matches"][0]["import_origin"]["importer"],
        "person"
    );
    assert_eq!(
        lab.api(&stage, "knowledge.search", json!({"query":"previous"}))["result"]["matches"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let sha = Digest::of_bytes(text.as_bytes()).to_string();
    let first = lab.api(
        &stage,
        "knowledge.provenance",
        json!({"digest":sha,"limit":1}),
    );
    let data = &first["result"];
    assert_eq!(data["provenance"][0]["source"], "Operations");
    assert_eq!(data["provenance"][0]["source_version"], "commit-1");
    assert_eq!(data["provenance"][0]["job"], job["job"]);
    assert_eq!(data["provenance"][0]["file"], "duplicate.txt");
    assert_eq!(data["provenance"][0]["chunk_digest"], sha);
    let more = json!({"digest":sha,"limit":1,"offset":data["next_offset"],"selection_digest":data["selection_digest"]});
    assert_eq!(
        lab.api(&stage, "knowledge.provenance", more.clone())["result"]["provenance"][0]["file"],
        "runbook.md"
    );
    let html = lab.request(
        &stage,
        "project",
        "knowledge.search",
        json!({"query":"needle"}),
        true,
    );
    let html = String::from_utf8(html.stdout).unwrap();
    assert!(
        html.contains("&lt;em&gt;needle") && html.contains("commit-1") && html.contains("person")
    );
    assert!(!lab
        .request(
            &stage,
            "other",
            "knowledge.provenance",
            json!({"digest":sha,"limit":1}),
            false
        )
        .status
        .success());
    let duplicate = lab.api(
        &stage,
        "knowledge.health",
        json!({"class":"duplicates","digest":sha,"limit":1}),
    );
    let group = &duplicate["result"]["sections"]["duplicates"];
    assert_eq!(group["count"], 2, "{duplicate}");
    let next = json!({"class":"duplicates","digest":sha,"offset":group["next_offset"],"limit":1,"selection_digest":duplicate["result"]["selection_digest"]});
    assert_ne!(
        lab.api(&stage, "knowledge.health", next.clone())["result"]["sections"]["duplicates"]
            ["items"][0]["path"],
        group["items"][0]["path"]
    );
    let previous = Digest::of_bytes(b"previous public document").to_string();
    let mut conflict = json!({"left_digest":sha,"right_digest":previous,"reason":"These source claims give incompatible procedures <untrusted>.","expected_revision":0,"idempotency_key":"conflict","preview":true});
    let preview = lab.request(
        &stage,
        "project",
        "knowledge.conflict.open",
        conflict.clone(),
        true,
    );
    assert!(String::from_utf8(preview.stdout)
        .unwrap()
        .contains("&lt;untrusted&gt;"));
    conflict["preview"] = false.into();
    let opened = lab.api(&stage, "knowledge.conflict.open", conflict.clone());
    assert_eq!(opened["ok"], true, "{opened}");
    assert_eq!(
        opened,
        lab.api(&stage, "knowledge.conflict.open", conflict.clone())
    );
    assert_eq!(lab.api(&stage, "knowledge.health", next)["ok"], false);
    let dashboard = lab.api(&stage, "knowledge.health", json!({}));
    assert_eq!(dashboard["result"]["sections"]["conflicts"]["count"], 1);
    assert_eq!(
        dashboard["result"]["sections"]["index_failures"]["count"],
        0
    );
    let dashboard = lab.request(&stage, "project", "knowledge.health", json!({}), true);
    let rendered = String::from_utf8(dashboard.stdout).unwrap();
    assert!(
        rendered.contains("Index failures")
            && rendered.contains("Duplicate chunks")
            && rendered.contains("&lt;untrusted&gt;")
    );
    conflict["idempotency_key"] = "resolve".into();
    conflict["expected_revision"] = 1.into();
    assert_eq!(
        lab.api(&stage, "knowledge.conflict.resolve", conflict.clone())["ok"],
        true
    );
    conflict["idempotency_key"] = "foreign".into();
    conflict["expected_revision"] = 0.into();
    conflict["right_digest"] = Digest::of_bytes(b"foreign confidential material")
        .to_string()
        .into();
    assert_eq!(
        lab.api(&stage, "knowledge.conflict.open", conflict)["ok"],
        false
    );
    lab.policy.execute("UPDATE knowledge_sources SET observed_from=observed_from+1,observed_through=observed_through+1 WHERE source_ref=?",[result["source_ref"].as_str()]).unwrap();
    let stale = lab.api(&stage, "knowledge.health", json!({"class":"stale"}));
    assert_eq!(
        stale["result"]["sections"]["stale"]["items"][0]["source"],
        "Operations"
    );
    lab.policy
        .execute(
            "DELETE FROM knowledge_sources WHERE source_ref=?",
            [result["source_ref"].as_str()],
        )
        .unwrap();
    assert_eq!(lab.api(&stage, "knowledge.provenance", more)["ok"], false);
    assert_eq!(
        lab.api(&stage, "knowledge.search", json!({"query":"needle"}))["result"]["matches"],
        json!([])
    );
    let html = lab.request(
        &stage,
        "project",
        "knowledge.import.status",
        json!({"job":job["job"]}),
        true,
    );
    assert!(String::from_utf8(html.stdout)
        .unwrap()
        .contains("Source import"));
    lab.owner
        .execute("DELETE FROM knowledge_curators", [])
        .unwrap();
    assert_eq!(
        lab.api(&stage, "knowledge.import.status", json!({"job":job["job"]}))["ok"],
        false
    );
}

#[test]
fn visibility_rebuild_and_refresh_use_scoped_owners_and_preserve_independent_admission() {
    let lab = Lab::new();
    let catalog = DurableCatalog::open(&lab.baseline).unwrap();
    let scope = Scope {
        tenant: "tenant",
        project: "project",
    };
    let previous = Digest::of_bytes(b"previous public document");
    let shared = Digest::of_bytes(b"shared content");
    let (rev, gen) = catalog
        .record_and_refresh(
            2,
            scope,
            Some(1),
            ["previous", "alternate"]
                .map(|s| {
                    (
                        b"shared content".to_vec(),
                        Observation {
                            source_ref: s.into(),
                            observed_at_unix_secs: 100,
                        },
                    )
                })
                .into(),
            &[previous.as_str(), shared.as_str()],
        )
        .unwrap();
    let base = catalog.snapshot().unwrap();
    lab.policy.execute("UPDATE knowledge_publications SET checkpoint_revision=?,checkpoint_digest=?,generation=?",params![rev as i64,base.checkpoint_digest().as_str(),gen as i64]).unwrap();
    lab.policy
        .execute(
            "INSERT INTO knowledge_sources VALUES ('tenant','project','alternate',100,100)",
            [],
        )
        .unwrap();
    lab.owner
        .execute(
            "INSERT INTO knowledge_curators VALUES('person','tenant','project')",
            [],
        )
        .unwrap();
    let pin = Digest::of_bytes(b"policy").to_string();
    let discovery = lab.api(
        &lab.baseline,
        "control.search",
        json!({"query":"alternate"}),
    );
    assert_eq!(
        discovery["result"]["groups"]["knowledge"]["matches"],
        json!([{"source_ref":"alternate"}]),
        "{discovery}"
    );
    let call = |name, fields| lab.api(&lab.baseline, name, fields);
    let edit = |expected, key, confirmation: Option<&str>| {
        let mut v = json!({"source_ref":"previous","policy_digest":pin,"expected_revision":expected,"idempotency_key":key,"preview":false});
        if let Some(confirmation) = confirmation {
            v["confirmation"] = confirmation.into();
        }
        v
    };
    lab.owner
        .execute(
            "INSERT INTO knowledge_curators VALUES('person','tenant','other')",
            [],
        )
        .unwrap();
    let inspect_other = |reference| {
        let out = lab.request(
            &lab.baseline,
            "other",
            "knowledge.source.inspect",
            json!({"source_ref":reference}),
            false,
        );
        assert!(!out.status.success());
        serde_json::from_slice::<Value>(&out.stdout).unwrap()
    };
    assert_eq!(inspect_other("previous"), inspect_other("nonexistent"));
    let action = edit(0, "archive", Some("ARCHIVE previous"));
    let mut preview = action.clone();
    preview.as_object_mut().unwrap().remove("confirmation");
    preview["preview"] = true.into();
    assert!(lab
        .request(
            &lab.baseline,
            "project",
            "knowledge.source.archive",
            preview,
            true
        )
        .status
        .success());
    assert_eq!(
        call(
            "knowledge.source.archive",
            edit(0, "bad", Some("ARCHIVE another"))
        )["ok"],
        false
    );
    let archive = call("knowledge.source.archive", action.clone());
    assert_eq!(archive["result"]["state"], "archived", "{archive}");
    assert_eq!(archive, call("knowledge.source.archive", action));
    assert_eq!(
        call("knowledge.search", json!({"query":"previous"}))["result"]["matches"],
        json!([])
    );
    assert_eq!(
        call("knowledge.search", json!({"query":"shared"}))["result"]["matches"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    lab.policy.execute("UPDATE knowledge_sources SET observed_from=101,observed_through=101 WHERE source_ref='previous'",[]).unwrap();
    assert_eq!(
        call(
            "knowledge.source.restore",
            edit(1, "restore", Some("RESTORE previous"))
        )["ok"],
        true
    );
    assert_eq!(
        call("knowledge.search", json!({"query":"previous"}))["result"]["matches"],
        json!([])
    );
    lab.policy.execute("UPDATE knowledge_sources SET observed_from=100,observed_through=100 WHERE source_ref='previous'",[]).unwrap();
    assert_eq!(
        call("knowledge.source.reindex", edit(2, "queue", None))["ok"],
        false
    );
    lab.owner
        .execute("DELETE FROM knowledge_curators", [])
        .unwrap();
    lab.owner
        .execute(
            "INSERT INTO knowledge_operators VALUES ('person','tenant','project')",
            [],
        )
        .unwrap();
    assert_eq!(
        call(
            "knowledge.source.archive",
            edit(2, "bad-role", Some("ARCHIVE previous"))
        )["ok"],
        false
    );
    let queued = call("knowledge.source.reindex", edit(2, "queue", None));
    let id = &queued["result"]["job"];
    let run = json!({"job":id,"expected_revision":1,"idempotency_key":"run","preview":false});
    assert_eq!(
        call("knowledge.reindex.status", json!({"job":id}))["result"]["state"],
        "queued",
        "{queued}"
    );
    let invalid = lab.api(
        &lab.root.join("wrong"),
        "knowledge.reindex.run",
        run.clone(),
    );
    assert_eq!(invalid["ok"], false);
    assert_eq!(
        call("knowledge.reindex.status", json!({"job":id}))["result"]["state"],
        "building"
    );
    let rebuilt = call("knowledge.reindex.run", run.clone());
    assert_eq!(rebuilt["result"]["state"], "indexed", "{rebuilt}");
    assert_eq!(rebuilt["result"]["result"]["documents"], 2);
    assert_eq!(rebuilt, call("knowledge.reindex.run", run));
    let next = call("knowledge.source.reindex", edit(3, "queue-cancel", None));
    let cancel = call(
        "knowledge.reindex.cancel",
        json!({"job":next["result"]["job"],"expected_revision":1,"idempotency_key":"cancel","preview":false}),
    );
    assert_eq!(cancel["result"]["state"], "cancelled", "{cancel}");
    let origin = lab.root.join("previous.md");
    fs::write(&origin, "renewed runbook").unwrap();
    let mut cmd = Command::new("python3");
    lab.configure(&mut cmd, &lab.baseline);
    let output = cmd
        .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("../knowledge_import.py"))
        .arg(&origin)
        .args([
            "--source",
            "previous",
            "--version",
            "v2",
            "--refresh",
            "previous",
            "--tenant",
            "tenant",
            "--project",
            "project",
            "--management",
            env!("CARGO_BIN_EXE_writ-manage-local"),
        ])
        .arg("--management-db")
        .arg(lab.root.join("management.db"))
        .arg("--credential")
        .arg(lab.root.join("token"))
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let receipt: Value = serde_json::from_slice(&output.stdout).unwrap();
    let staged = &receipt["job"]["result"];
    let path = lab.stages.join(staged["slot"].as_str().unwrap());
    let new = DurableCatalog::open(&path).unwrap().snapshot().unwrap();
    assert!(new
        .catalog()
        .resolve_all(scope, &[previous.as_str()])
        .is_err());
    let same = new
        .catalog()
        .resolve_all(scope, &[shared.as_str()])
        .unwrap();
    assert_eq!(same[0].observations().len(), 1);
    assert_eq!(
        same[0].observations().first().unwrap().source_ref,
        "alternate"
    );
    assert_eq!(
        catalog.snapshot().unwrap().checkpoint_digest(),
        base.checkpoint_digest()
    );
    lab.policy.execute("UPDATE knowledge_publications SET checkpoint_revision=?,checkpoint_digest=?,generation=?",params![staged["checkpoint_revision"].as_str(),staged["checkpoint_digest"].as_str(),staged["generation"].as_str()]).unwrap();
    lab.policy
        .execute(
            "INSERT INTO knowledge_sources VALUES('tenant','project',?,?,?)",
            params![
                staged["source_ref"].as_str(),
                staged["observed_at"].as_i64(),
                staged["observed_at"].as_i64()
            ],
        )
        .unwrap();
    assert_eq!(
        lab.api(&path, "knowledge.search", json!({"query":"renewed"}))["result"]["matches"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    lab.owner
        .execute(
            "INSERT INTO knowledge_curators VALUES ('person','tenant','project')",
            [],
        )
        .unwrap();
    let archived = lab.api(
        &path,
        "knowledge.source.archive",
        edit(4, "all-versions", Some("ARCHIVE previous")),
    );
    assert_eq!(archived["ok"], true, "{archived}");
    assert_eq!(
        lab.api(&path, "knowledge.search", json!({"query":"renewed"}))["result"]["matches"],
        json!([])
    );
    assert_eq!(
        lab.policy
            .query_row("SELECT count(*) FROM knowledge_purge_receipts", [], |r| r
                .get::<_, i64>(
                0
            ))
            .unwrap(),
        0
    );
}

#[test]
fn m12_v1_operator_stages_provenance_once_through_real_curator() {
    let lab = Lab::new();
    let path = lab.root.join("export.cypher");
    // The neighbor requires two chunks even though the source fits in one.
    let data = format!("CREATE (:Rule {{_dump_id: 'R1', rule_id: 'RULE-A', project: 'project', statement: 'operator guidance', mandatory: true}});\n\
        CREATE (:Rule {{_dump_id: 'R2', rule_id: 'RULE-B', project: 'project', statement: '{}'}});\n\
        MATCH (a {{_dump_id: 'R1'}}), (b {{_dump_id: 'R2'}}) CREATE (a)-[:TEACHES]->(b);\n", "related ".repeat(200));
    fs::write(&path, &data).unwrap();
    let hash = Digest::of_bytes(data.as_bytes());
    let invoke = |action: &str, pin: Option<&str>| {
        let mut cmd = Command::new("python3");
        lab.configure(&mut cmd, &lab.baseline);
        cmd.arg("-B")
            .arg(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/../../m12/migration-fixtures/import_v1.py"
            ))
            .arg(action)
            .arg(&path)
            .args([
                "--source-commit",
                &"b".repeat(40),
                "--export-sha256",
                &hash.as_str()[7..],
                "--tenant",
                "tenant",
                "--project",
                "project",
            ]);
        if let Some(pin) = pin {
            cmd.args([
                "--review-sha256",
                pin,
                "--management",
                env!("CARGO_BIN_EXE_writ-manage-local"),
                "--management-db",
            ])
            .arg(lab.root.join("management.db"))
            .arg("--credential")
            .arg(lab.root.join("token"));
        }
        cmd.output().unwrap()
    };
    let review = invoke("preview", None);
    assert!(
        review.status.success(),
        "{}",
        String::from_utf8_lossy(&review.stderr)
    );
    let review: Value = serde_json::from_slice(&review.stdout).unwrap();
    let pin = review["review_sha256"].as_str().unwrap();
    assert!(!invoke("stage", Some(pin)).status.success());
    lab.owner
        .execute(
            "INSERT INTO knowledge_curators VALUES ('person','tenant','project')",
            [],
        )
        .unwrap();
    let stage = invoke("stage", Some(pin));
    assert!(
        stage.status.success(),
        "{}",
        String::from_utf8_lossy(&stage.stderr)
    );
    let replay = invoke("stage", Some(pin));
    assert!(replay.status.success());
    assert_eq!(stage.stdout, replay.stdout);
    let report: Value = serde_json::from_slice(&stage.stdout).unwrap();
    assert_eq!(report["knowledge_receipt"]["job"]["state"], "indexed");
    let result = &report["knowledge_receipt"]["job"]["result"];
    assert_eq!(result["admitted"], false);
    let lookup =
        json!({"job":report["knowledge_receipt"]["job"]["job"],"legacy_id":"R1","limit":5});
    assert_eq!(
        lab.api(&lab.baseline, "knowledge.doctrine.edges", lookup.clone())["ok"],
        false
    );
    let selected = lab.stages.join(result["slot"].as_str().unwrap());
    assert_eq!(
        lab.api(
            &lab.baseline,
            "knowledge.search",
            json!({"query":"guidance"})
        )["result"]["matches"],
        json!([])
    );
    lab.policy.execute(
        "UPDATE knowledge_publications SET checkpoint_revision=?,checkpoint_digest=?,generation=?",
        params![result["checkpoint_revision"].as_str(), result["checkpoint_digest"].as_str(), result["generation"].as_str()],
    ).unwrap();
    lab.policy
        .execute(
            "INSERT INTO knowledge_sources VALUES ('tenant','project',?,?,?)",
            params![
                result["source_ref"].as_str(),
                result["observed_at"].as_i64(),
                result["observed_at"].as_i64()
            ],
        )
        .unwrap();
    let wrong_scope = lab.request(
        &selected,
        "other",
        "knowledge.doctrine.edges",
        lookup.clone(),
        false,
    );
    assert!(!wrong_scope.status.success());
    let visible = lab.api(&selected, "knowledge.doctrine.edges", lookup.clone());
    assert_eq!(
        visible["result"]["doctrine"]["relationships"][0]["type"], "TEACHES",
        "{visible}"
    );
    assert_eq!(
        visible["result"]["doctrine"]["relationships"][0]["target"],
        "R2"
    );
    assert_eq!(visible["result"]["doctrine"]["truncated"], false);
    let hit = lab.api(&selected, "knowledge.search", json!({"query":"guidance"}));
    assert_eq!(
        hit["result"]["matches"].as_array().unwrap().len(),
        1,
        "{hit}"
    );
    let imported: Value =
        serde_json::from_str(hit["result"]["matches"][0]["text"].as_str().unwrap()).unwrap();
    assert_eq!(imported["public_identity"]["rule_id"], "RULE-A");
    assert_eq!(imported["content"]["statement"], "operator guidance");
    assert_eq!(imported["legacy_id"], "R1");
    assert_eq!(imported["quarantined_claims"], json!(["mandatory"]));
    assert_eq!(imported["scope"]["project"], "project");
    lab.policy
        .execute(
            "DELETE FROM knowledge_sources WHERE source_ref=?",
            [result["source_ref"].as_str()],
        )
        .unwrap();
    assert_eq!(
        lab.api(&selected, "knowledge.doctrine.edges", lookup)["ok"],
        false
    );
    lab.owner
        .execute("DELETE FROM knowledge_curators", [])
        .unwrap();
    assert!(!invoke("stage", Some(pin)).status.success());
}
