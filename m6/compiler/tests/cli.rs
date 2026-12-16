//! Exercise the executable with its normal file and standard-input entry points.
#![allow(clippy::unwrap_used)]

use std::io::Write;
use std::process::{Command, Stdio};

const CLI: &str = env!("CARGO_BIN_EXE_writ-policy-compile");

#[test]
fn file_and_stdin_emit_identical_canonical_reports_and_refusals_use_status_one() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/fixtures/deny.input.json");
    let file = Command::new(CLI).arg(path).output().unwrap();
    assert!(file.status.success());
    assert!(file.stderr.is_empty());

    let mut child = Command::new(CLI)
        .arg("-")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(include_bytes!("../fixtures/deny.input.json"))
        .unwrap();
    let piped = child.wait_with_output().unwrap();
    assert!(piped.status.success());
    assert_eq!(file.stdout, piped.stdout);

    let document = writ_kernel::json::parse(&file.stdout).unwrap();
    let canonical = writ_kernel::json::canonical(&document).unwrap();
    assert_eq!(file.stdout, format!("{canonical}\n").as_bytes());

    let refusal = Command::new(CLI)
        .arg("-")
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert_eq!(refusal.status.code(), Some(1));
    assert!(refusal.stderr.is_empty());
    let document = writ_kernel::json::parse(&refusal.stdout).unwrap();
    assert_eq!(
        document.get("status").and_then(|value| value.as_str()),
        Some("refused")
    );
}

#[test]
fn shadow_compares_observations_without_issuing_authority() {
    use writ_kernel::json::{self, obj, s, Digest, Value};

    let case = json::parse(
        include_str!("../../../m1/fixtures/sets/golden-decisions.jsonl")
            .lines()
            .next()
            .unwrap()
            .as_bytes(),
    )
    .unwrap();
    let input = case.get("input").unwrap();
    let request = input.get("request").unwrap();
    let sha = Digest::of_bytes(json::canonical(request).unwrap().as_bytes());
    let invoke = |status: &str, binding: &str, project: &Value| {
        let v1 = obj([
            ("source_commit", s(&"1".repeat(40))),
            (
                "evidence_sha256",
                s(Digest::of_bytes(b"observed host verdict").as_str()),
            ),
            ("tenant", request.get("tenant_id").unwrap().clone()),
            ("project", project.clone()),
            ("outcome", s(status)),
            ("request_sha256", s(binding)),
        ]);
        let envelope = obj([
            ("contract", s("writ-shadow-decision/1")),
            ("v1_observation", v1),
            ("v2_input", input.clone()),
        ]);
        let pin = Digest::of_bytes(envelope.to_json_text().as_bytes());
        let mut child = Command::new(CLI)
            .args(["--shadow-decision", pin.as_str(), "-"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(envelope.to_json_text().as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let project = request.get("project_id").unwrap();
    for (status, comparison, code) in [
        ("allow", "match", 0),
        ("deny", "divergence", 1),
        ("unobserved", "inconclusive", 1),
    ] {
        let run = invoke(status, sha.as_str(), project);
        assert_eq!(run.status.code(), Some(code));
        let report = json::parse(&run.stdout).unwrap();
        assert_eq!(report.get("comparison"), Some(&s(comparison)));
        assert_eq!(report.get("runtime_authority"), Some(&Value::Bool(false)));
        assert_eq!(
            report.get("v2_decision").unwrap().get("status"),
            Some(&s("allow"))
        );
    }
    assert_eq!(
        invoke("allow", sha.as_str(), &s("foreign")).status.code(),
        Some(2)
    );
    assert_eq!(
        invoke("allow", Digest::of_bytes(b"other").as_str(), project)
            .status
            .code(),
        Some(2)
    );
}
