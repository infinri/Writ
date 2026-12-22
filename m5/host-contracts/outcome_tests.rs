use super::*;
use writ_kernel::json;

const BROKER: [(BrokerStatus, &str, &str); 5] = [
    (BrokerStatus::Allow, "allow", "continue_in_broker"),
    (BrokerStatus::Deny, "deny", "blocked"),
    (
        BrokerStatus::RequireApproval,
        "require_approval",
        "needs_writ_approval",
    ),
    (BrokerStatus::Unavailable, "unavailable", "blocked"),
    (BrokerStatus::Invalid, "invalid", "blocked"),
];

const ADAPTER: [(AdapterRefusal, &str, &str); 6] = [
    (
        AdapterRefusal::UnregisteredTool,
        "unregistered_tool",
        "deny",
    ),
    (AdapterRefusal::Malformed, "malformed", "invalid"),
    (AdapterRefusal::Oversized, "oversized", "invalid"),
    (AdapterRefusal::HostFailure, "host_failure", "unavailable"),
    (
        AdapterRefusal::IdentityUnverified,
        "identity_unverified",
        "deny",
    ),
    (
        AdapterRefusal::UnsupportedWorkflowOperation,
        "unsupported_workflow_operation",
        "deny",
    ),
];

fn expected(
    mode: &str,
    label: &str,
    source: &str,
    status: Value,
    disposition: &str,
    reason: &str,
) -> Value {
    obj([
        ("contract_version", s("writ-host-outcome/1")),
        ("mode", s(mode)),
        ("label", s(label)),
        ("source", s(source)),
        ("status", status),
        ("disposition", s(disposition)),
        ("reason", s(reason)),
    ])
}

#[test]
fn broker_decisions_project_per_mode_without_granting_host_dispatch() {
    for (status, name, disposition) in BROKER {
        assert_eq!(
            HostOutcome::Broker(Mode::Advisory, status).to_value(),
            expected(
                "advisory",
                "advisory",
                "broker",
                s(name),
                "observation_only",
                "policy"
            )
        );
        assert_eq!(
            HostOutcome::Broker(Mode::Governed, status).to_value(),
            expected(
                "governed",
                "governed",
                "broker",
                s(name),
                disposition,
                "policy"
            )
        );
    }
}

#[test]
fn adapter_refusals_remain_ungoverned_or_blocked() {
    for (refusal, reason, status) in ADAPTER {
        assert_eq!(
            HostOutcome::Adapter(Mode::Advisory, refusal).to_value(),
            expected(
                "advisory",
                "ungoverned",
                "adapter",
                Value::Null,
                "observation_only",
                reason
            )
        );
        assert_eq!(
            HostOutcome::Adapter(Mode::Governed, refusal).to_value(),
            expected(
                "governed",
                "governed",
                "adapter",
                s(status),
                "blocked",
                reason
            )
        );
    }
}

#[test]
fn outcome_projection_matches_portability_fixtures() {
    let mut projections = Vec::new();
    for mode in [Mode::Advisory, Mode::Governed] {
        projections
            .extend(BROKER.map(|(status, _, _)| HostOutcome::Broker(mode, status).to_value()));
        projections
            .extend(ADAPTER.map(|(refusal, _, _)| HostOutcome::Adapter(mode, refusal).to_value()));
    }
    let Value::Arr(cases) = json::parse(include_bytes!("portability.json")).unwrap() else {
        panic!("portability fixture must be an array");
    };
    let mut checked = Vec::new();
    for case in cases {
        let Some(Value::Arr(outcomes)) = case.get("expected_outcomes") else {
            continue;
        };
        let case_id = case.get("id").and_then(Value::as_str).unwrap();
        checked.push(case_id.to_owned());
        assert!(!outcomes.is_empty(), "{case_id}");
        for expected in outcomes {
            let mut expected = expected.as_obj().unwrap().clone();
            expected.insert("contract_version".to_owned(), s("writ-host-outcome/1"));
            assert!(projections.contains(&Value::Obj(expected)), "{case_id}");
        }
    }
    assert_eq!(
        checked,
        [
            "host-unavailable",
            "nested-subagent",
            "permission-prompt",
            "unknown-tool",
            "direct-promotion",
        ]
    );
}
