#![allow(clippy::unwrap_used)]
use serde_json::Value;
use std::{collections::BTreeSet, process::Command};
use writ_policy_management_lab::{error_help::ERROR_KINDS, error_response};

#[test]
fn every_wire_error_has_recovery_and_a_shipped_offline_topic() {
    let schema: Value = serde_json::from_str(include_str!(
        "../../../docs/contracts/management/draft-response.schema.json"
    ))
    .unwrap();
    let expected: BTreeSet<_> = schema["$defs"]["error"]["properties"]["code"]["enum"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let mut covered = BTreeSet::new();
    let output = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"))
        .arg("help")
        .output()
        .unwrap();
    assert!(output.status.success());
    let shipped = include_str!("../../ui_assets/management-help.html");
    assert_eq!(output.stdout, shipped.as_bytes());
    for kind in ERROR_KINDS {
        let help = kind.help();
        assert!(covered.insert(help.code));
        let raw = error_response(*kind);
        let response: Value = serde_json::from_slice(&raw).unwrap();
        let error = &response["error"];
        assert_eq!(error.as_object().unwrap().len(), 3);
        assert_eq!(error["code"], help.code);
        assert_eq!(error["pointer"], "");
        let message = error["message"].as_str().unwrap();
        for field in [help.message, help.cause, help.recovery] {
            assert!(!field.is_empty() && message.contains(field));
        }
        assert!(message.ends_with(&format!("management-help.html#{}", help.code)));
        assert!(shipped.contains(&format!("id=\"{}\"", help.code)));
        let page = writ_local_management::views::error_page(&raw);
        assert!(page.contains(&format!("href=\"#{}\"", help.code)));
        assert!(page.contains(&format!("id=\"{}\"", help.code)));
    }
    assert_eq!(covered, expected);
}

#[test]
fn local_refusal_serves_html_without_disclosing_requested_paths() {
    let private = "/missing/confidential-path-canary";
    let run = |html| {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"));
        cmd.args(["knowledge", private, private]);
        if html {
            cmd.arg("--html");
        }
        let response = cmd.output().unwrap();
        assert!(!response.status.success());
        let body = String::from_utf8(response.stdout).unwrap();
        assert!(!body.contains("confidential-path-canary"));
        body
    };
    let html = run(true);
    assert!(html.contains("<h1 tabindex=\"-1\">Management request failed</h1>"));
    assert!(html.contains("href=\"#UNAUTHORIZED\""));
    let json: Value = serde_json::from_str(&run(false)).unwrap();
    assert_eq!(json["error"]["code"], "UNAUTHORIZED");
}
