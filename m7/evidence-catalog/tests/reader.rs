use evidence_catalog::{DurableCatalog, Observation, Scope};
use std::fs;
use std::io::Write;
use std::process::{Command, Stdio};
use writ_kernel::json::{self, Digest};

#[test]
fn cli_uses_only_the_pinned_generation_and_bounds_query_input() {
    let dir = std::env::temp_dir().join(format!("writ-evidence-read-test-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let original = b"one local record";
    let digest = Digest::of_bytes(original);
    let scope = Scope {
        tenant: "test",
        project: "catalog",
    };
    let catalog = DurableCatalog::create(&dir, 128).unwrap();
    let (revision, generation) = catalog
        .record_and_refresh(
            0,
            scope,
            None,
            vec![(
                original.to_vec(),
                Observation {
                    source_ref: "source".into(),
                    observed_at_unix_secs: 1,
                },
            )],
            &[digest.as_str()],
        )
        .unwrap();
    let snapshot = catalog.snapshot().unwrap();
    let pin = snapshot.checkpoint_digest().as_str();
    let read = |query: &[u8], project: &str, checksum: &str, bytes: &str, options: &[&str]| {
        let mut process = Command::new(env!("CARGO_BIN_EXE_writ-evidence-read"))
            .arg(&dir)
            .args([
                "test",
                project,
                &revision.to_string(),
                checksum,
                &generation.to_string(),
                "10",
                "1",
                bytes,
            ])
            .args(options)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        // A refused pin may close input before reading any query bytes.
        let _ = process.stdin.take().unwrap().write_all(query);
        process.wait_with_output().unwrap()
    };
    let result = read(b"one", "catalog", pin, "16", &[]);
    assert!(result.status.success());
    let parsed = json::parse(&result.stdout).unwrap();
    let hit = &parsed.get("matches").unwrap().as_arr().unwrap()[0];
    assert_eq!(hit.get("digest").unwrap().as_str(), Some(digest.as_str()));
    assert_eq!(hit.get("text").unwrap().as_str(), Some("one local record"));
    for refused in [
        read(b"one", "other", pin, "16", &[]),
        read(&[b'x'; 257], "catalog", pin, "16", &[]),
        read(b"one", "catalog", digest.as_str(), "16", &[]),
    ] {
        assert!(!refused.status.success());
        assert!(refused.stdout.is_empty());
    }
    let batch = read(b"one\nabsent\none", "catalog", pin, "16", &["--lines"]);
    assert!(batch.status.success());
    let documents: Vec<_> = batch
        .stdout
        .split(|&byte| byte == b'\n')
        .filter(|line| !line.is_empty())
        .map(|line| json::parse(line).unwrap())
        .collect();
    assert_eq!(documents.len(), 3);
    assert_eq!(documents[0], parsed);
    assert_eq!(documents[2], parsed);
    assert!(documents[1]
        .get("matches")
        .unwrap()
        .as_arr()
        .unwrap()
        .is_empty());
    assert!(read(&[b'x'; 256], "catalog", pin, "16", &["--lines"])
        .status
        .success());
    assert!(!read(&[b'x'; 257], "catalog", pin, "16", &["--lines"])
        .status
        .success());
    let inspected = read(b"one local", "catalog", pin, "16", &["--inspect"]);
    assert!(inspected.status.success());
    let trace = json::parse(&inspected.stdout).unwrap();
    assert_eq!(
        trace.get("contract"),
        Some(&json::s("writ-advisory-retrieval-inspection/1"))
    );
    assert_eq!(trace.get("eligible_candidates"), Some(&json::Value::Int(1)));
    assert_eq!(trace.get("abstention"), Some(&json::Value::Null));
    assert_eq!(trace.get("checkpoint_digest"), Some(&json::s(pin)));
    let inspected_hit = &trace.get("matches").unwrap().as_arr().unwrap()[0];
    assert_eq!(hit.get("digest"), inspected_hit.get("digest"));
    assert_eq!(
        inspected_hit.get("matched_terms"),
        Some(&json::Value::Int(2))
    );
    assert!(inspected_hit.get("text").is_none());

    for (query, cap, reason, eligible) in [
        ("one", "1", "no_payload_fits", json::Value::Int(0)),
        ("absent", "16", "no_matching_terms", json::Value::Int(0)),
        (
            "one unknown unusual unrelated",
            "16",
            "insufficient_evidence",
            json::Value::Int(0),
        ),
        (
            "the and how",
            "16",
            "no_matching_terms",
            json::Value::Int(0),
        ),
        ("one", "0", "context_budget_zero", json::Value::Null),
    ] {
        let output = read(
            query.as_bytes(),
            "catalog",
            pin,
            cap,
            &["--inspect", "--lines"],
        );
        assert!(output.status.success());
        let trace = json::parse(&output.stdout).unwrap();
        assert_eq!(trace.get("abstention"), Some(&json::s(reason)));
        assert_eq!(trace.get("eligible_candidates"), Some(&eligible));
        assert!(trace.get("matches").unwrap().as_arr().unwrap().is_empty());
    }
    // Source and freshness apply to the same catalogued observation. The
    // reader and inspector must use the same filtered index and budgets.
    let selected = ["--source-window", "source", "1", "1"];
    assert_eq!(
        read(b"one", "catalog", pin, "16", &selected).stdout,
        result.stdout
    );
    for options in [
        vec![
            "--source-window",
            "source",
            "2",
            "9",
            "--source-window",
            "other",
            "0",
            "1",
        ],
        vec!["--source-window", "source", "0", "0"],
        vec!["--no-sources"],
    ] {
        let output = read(b"one", "catalog", pin, "16", &options);
        assert!(output.status.success());
        assert_eq!(
            json::parse(&output.stdout).unwrap().get("matches"),
            Some(&json::Value::Arr(vec![]))
        );
        let mut inspect = options;
        inspect.push("--inspect");
        let trace = read(b"one", "catalog", pin, "16", &inspect);
        assert!(trace.status.success());
        let doc = json::parse(&trace.stdout).unwrap();
        assert_eq!(
            doc.get("contract"),
            Some(&json::s("writ-advisory-retrieval-inspection/2"))
        );
        assert_eq!(doc.get("eligible_candidates"), Some(&json::Value::Int(0)));
        assert_eq!(doc.get("abstention"), Some(&json::s("no_matching_terms")));
        assert!(doc.get("source_windows").is_some());
    }
    for options in [
        vec!["--source-window", "source", "9", "1"],
        vec![
            "--source-window",
            "source",
            "0",
            "1",
            "--source-window",
            "source",
            "2",
            "9",
        ],
        vec!["--no-sources", "--source-window", "source", "0", "1"],
    ] {
        let output = read(b"one", "catalog", pin, "16", &options);
        assert!(!output.status.success());
        assert!(output.stdout.is_empty());
    }
    let foreign = read(b"one", "other", pin, "16", &["--inspect"]);
    assert!(!foreign.status.success());
    assert!(foreign.stdout.is_empty());
    fs::remove_dir_all(dir).unwrap();
}
