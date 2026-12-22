use super::*;
use writ_kernel::json::{obj, s};

fn event(tool: &str, arguments: &str) -> Value {
    obj([
        ("contract_version", s("2.0")),
        ("kind", s("tool_call_proposal")),
        ("request_id", s("local-request")),
        ("sequence", Value::Int(2)),
        ("event_id", s("provider-event")),
        (
            "call",
            obj([
                ("call_id", s("provider-call")),
                ("name", s(tool)),
                ("arguments_json", s(arguments)),
            ]),
        ),
    ])
}

fn decode(value: &Value) -> Result<ToolEvent, ToolEventError> {
    let wire = json::canonical(value).unwrap();
    decode_tool_event(wire.as_bytes(), "local-request", 2)
}

#[test]
fn decodes_named_string_arguments_using_registered_schema() {
    let decoded = decode(&event("inspect_source", r#"{"path":"src/résumé.rs"}"#)).unwrap();
    assert_eq!(decoded.event_id, "provider-event");
    assert_eq!(decoded.call_id, "provider-call");
    assert_eq!(
        decoded.proposal,
        Proposal::Tool {
            name: "inspect_source".into(),
            arguments: vec![ToolArgument {
                name: "path".into(),
                value: "src/résumé.rs".into()
            }]
            .into(),
        }
    );
}

#[test]
fn refuses_other_stream_positions_versions_and_event_kinds() {
    let value = event("inspect_diff", r#"{"selection":"working tree"}"#);
    let wire = json::canonical(&value).unwrap();
    for (request, sequence) in [("other", 2), ("local-request", 1), ("local-request", 3)] {
        assert_eq!(
            decode_tool_event(wire.as_bytes(), request, sequence),
            Err(ToolEventError::UnexpectedEvent)
        );
    }
    let Value::Obj(mut members) = value else {
        unreachable!()
    };
    members.insert("contract_version".into(), s("3.0"));
    assert_eq!(
        decode(&Value::Obj(members.clone())),
        Err(ToolEventError::UnexpectedEvent)
    );
    members.insert("contract_version".into(), s("2.0"));
    members.insert("kind".into(), s("completed"));
    assert_eq!(
        decode(&Value::Obj(members)),
        Err(ToolEventError::UnexpectedEvent)
    );
}

#[test]
fn refuses_duplicate_keys_wrong_wire_types_and_unknown_fields() {
    let valid = json::canonical(&event("inspect_diff", r#"{"selection":"working tree"}"#)).unwrap();
    let duplicate_event = format!(r#"{{"request_id":"ignored",{}"#, &valid[1..]);
    assert_eq!(
        decode_tool_event(duplicate_event.as_bytes(), "local-request", 2),
        Err(ToolEventError::Malformed)
    );
    for (tool, arguments) in [
        (
            "inspect_diff",
            r#"{"selection":"first","selection":"second"}"#,
        ),
        (
            "inspect_diff",
            r#"{"selection":"first","select\u0069on":"second"}"#,
        ),
        ("inspect_diff", r#"{"selection":3}"#),
        ("inspect_diff", r#"{"selection":["working tree"]}"#),
        (
            "inspect_diff",
            r#"{"selection":"working tree","permission":"allow"}"#,
        ),
        ("inspect_diff", r#"{"path":"src/lib.rs"}"#),
        ("inspect_diff", r#"["working tree"]"#),
        ("inspect_diff", r#"{}"#),
        ("inspect_diff", r#"{"selection":"\u0000"}"#),
        ("unregistered", r#"{"selection":"working tree"}"#),
    ] {
        assert_eq!(
            decode(&event(tool, arguments)),
            Err(ToolEventError::InvalidProposal)
        );
    }
    let Value::Obj(mut members) = event("inspect_diff", r#"{"selection":"working tree"}"#) else {
        unreachable!()
    };
    members.insert("permission".into(), s("allow"));
    assert_eq!(decode(&Value::Obj(members)), Err(ToolEventError::Malformed));
}

#[test]
fn absent_and_explicit_null_optional_fields_are_equivalent() {
    let required = event("inspect_diff", r#"{"selection":"working tree"}"#);
    let Value::Obj(mut members) = required.clone() else {
        unreachable!();
    };
    for field in [
        "text",
        "structured_output",
        "usage",
        "finish_reason",
        "error_code",
        "retryable",
    ] {
        members.insert(field.into(), Value::Null);
    }
    assert_eq!(decode(&Value::Obj(members.clone())), decode(&required));

    members.insert("usage".into(), obj([("input_tokens", Value::Int(12))]));
    assert_eq!(decode(&Value::Obj(members)), Err(ToolEventError::Malformed));
}

#[test]
fn byte_limit_is_applied_before_json_decode() {
    let mut valid = json::canonical(&event("inspect_diff", r#"{"selection":"working tree"}"#))
        .unwrap()
        .into_bytes();
    valid.resize(MAX_EVENT_BYTES, b' ');
    assert!(decode_tool_event(&valid, "local-request", 2).is_ok());
    valid.push(b' ');
    assert_eq!(
        decode_tool_event(&valid, "local-request", 2),
        Err(ToolEventError::Oversized)
    );
}

#[test]
fn wire_refusal_falls_back_to_a_valid_eligible_provider() {
    use writ_agent_runner_stub::{AgentRunner, AttemptOutcome, Run};
    use writ_model_contract::{
        Egress, ModelAdapter, ProviderBinding, ProviderError, Request, Residency, RoutingPolicy,
        Scope, Task,
    };

    struct Replay(Vec<u8>);
    impl ModelAdapter for Replay {
        fn propose(&self, _: &Request<'_>) -> Result<Proposal, ProviderError> {
            decode_tool_event(&self.0, "local-request", 2)
                .map(|event| event.proposal)
                .map_err(|_| ProviderError::InvalidResponse)
        }
    }

    let replay = |args| {
        Replay(
            json::canonical(&event("inspect_diff", args))
                .unwrap()
                .into_bytes(),
        )
    };
    let invalid = replay(r#"{"selection":false}"#);
    let valid = replay(r#"{"selection":"working tree"}"#);
    let scope = Scope {
        tenant: "tenant",
        project: "project",
    };
    let binding = |id, adapter| ProviderBinding {
        id,
        residency: Residency::Local,
        egress: Egress::None,
        capabilities: &[Capability::StructuredTools],
        adapter,
    };
    let runner = AgentRunner {
        policies: &[RoutingPolicy {
            scope,
            allowed_providers: &["invalid", "valid"],
            allowed_residencies: &[Residency::Local],
            approved_endpoints: &[],
        }],
        providers: &[binding("invalid", &invalid), binding("valid", &valid)],
    };
    let mut attempts = Vec::new();
    let request = Request {
        capability: Capability::StructuredTools,
        task: Task::Review,
        prompt: "review fixture",
    };
    let result =
        runner.managed_with_observer(scope, &request, |attempt| attempts.push(attempt.outcome));
    assert!(matches!(result, Run::Proposed(Proposal::Tool { name, .. }) if name == "inspect_diff"));
    assert_eq!(
        attempts,
        [AttemptOutcome::InvalidProposal, AttemptOutcome::Proposed]
    );
}
