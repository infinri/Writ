use std::io::{BufReader, Cursor};

use writ_model_contract::{Proposal, Task, ToolArgument};

use super::*;
use crate::stream::{MeterReading, MeteredFailure, TokenBudget, Usage};

const ATTEMPT: TransportAttempt<'static> = TransportAttempt {
    request_id: "managed-request",
    provider_id: "openai-provider",
    sequence: 1,
};
const MODEL: &str = "configured-model";
const USAGE: Usage = Usage {
    input_tokens: 12,
    output_tokens: 4,
};
const LIMITS: Limits = Limits {
    bytes: 8192,
    events: 12,
    input_tokens: 40,
    output_tokens: 20,
};
const USAGE_CHUNK: &str =
    r#""choices":[],"usage":{"prompt_tokens":12,"completion_tokens":4,"total_tokens":16}"#;
const STOP_CHUNK: &str = r#""choices":[{"index":0,"delta":{},"finish_reason":"stop"}]"#;

fn wire(chunks: &[&str]) -> String {
    let mut stream = String::new();
    for chunk in chunks {
        stream.push_str(&format!(
            "data: {{\"id\":\"ch_1\",\"object\":\"chat.completion.chunk\",\"model\":\"{MODEL}\",{chunk}}}\r\n\r\n"
        ));
    }
    stream.push_str("data: [DONE]\r\n\r\n");
    stream
}

fn normalize(raw: &str, capability: Capability) -> Result<Vec<u8>, Failure> {
    normalize_chat_completions(
        BufReader::with_capacity(7, raw.as_bytes()),
        ATTEMPT,
        MODEL,
        capability,
        LIMITS,
        || false,
    )
}

#[test]
fn encodes_provider_controls_and_only_the_closed_proposal_schemas() {
    let mut request = Request {
        task: Task::Review,
        capability: Capability::StructuredTools,
        prompt: "synthetic\ncontent",
    };
    let encoded = chat_completions_body(MODEL, &request, 20).unwrap();
    let body = parse_object(encoded.as_bytes()).unwrap();
    assert_eq!(field(&body, "model"), Some(MODEL));
    assert_eq!(body.get("n"), Some(&Value::Int(1)));
    assert_eq!(body.get("max_completion_tokens"), Some(&Value::Int(20)));
    assert_eq!(
        body["stream_options"].get("include_usage"),
        Some(&Value::Bool(true))
    );
    assert_eq!(
        body["messages"].as_arr().unwrap()[0]
            .get("content")
            .unwrap()
            .as_str(),
        Some(request.prompt)
    );
    assert_eq!(field(&body, "tool_choice"), Some("required"));
    let tools = body["tools"].as_arr().unwrap();
    assert_eq!(tools.len(), ProposalTool::ALL.len());
    for (tool, expected) in tools.iter().zip(ProposalTool::ALL) {
        let (name, argument) = expected.fields();
        let function = tool.get("function").unwrap();
        let params = function.get("parameters").unwrap();
        assert_eq!(function.get("name").unwrap().as_str(), Some(name));
        assert_eq!(
            params.get("required"),
            Some(&Value::Arr(vec![Value::Str(argument.into())]))
        );
        assert_eq!(
            params.get("additionalProperties"),
            Some(&Value::Bool(false))
        );
    }
    request.capability = Capability::Text;
    let body = chat_completions_body(MODEL, &request, 20).unwrap();
    assert!(!parse_object(body.as_bytes()).unwrap().contains_key("tools"));
    assert_eq!(
        chat_completions_body(MODEL, &request, 0),
        Err(Failure::Budget)
    );
    assert_eq!(
        chat_completions_body(MODEL, &request, u64::MAX),
        Err(Failure::Budget)
    );
    assert_eq!(
        chat_completions_body("https://example.com", &request, 20),
        Err(Failure::Correlation)
    );
}

#[test]
fn translates_ordered_text_and_settles_only_against_the_attempt_meter() {
    let raw = wire(&[
        r#""choices":[{"index":0,"delta":{"role":"assistant","content":"alpha "},"finish_reason":null}],"usage":null"#,
        r#""choices":[{"index":0,"delta":{"content":"beta"},"finish_reason":null}]"#,
        STOP_CHUNK,
        USAGE_CHUNK,
    ]);
    let normalized = normalize(&raw, Capability::Text).unwrap();
    assert!(String::from_utf8_lossy(&normalized).contains(r#""event_id":"1:0""#));
    let reservation = Usage {
        input_tokens: LIMITS.input_tokens,
        output_tokens: LIMITS.output_tokens,
    };
    for measured in [
        USAGE,
        Usage {
            output_tokens: 3,
            ..USAGE
        },
    ] {
        let mut budget = TokenBudget::new(ATTEMPT.request_id, reservation);
        let result = Stream::new(ATTEMPT.request_id, Capability::Text, LIMITS)
            .consume_metered_ndjson(
                &mut budget,
                ATTEMPT.provider_id,
                |attempt, limit| {
                    assert_eq!(attempt, ATTEMPT);
                    assert_eq!(limit, reservation);
                    Ok(Cursor::new(&normalized))
                },
                || false,
                |attempt| {
                    Some(MeterReading {
                        attempt,
                        usage: measured,
                    })
                },
            );
        if measured == USAGE {
            assert_eq!(
                result.unwrap().proposals,
                [Proposal::Text("alpha beta".into())]
            );
        } else {
            assert_eq!(result, Err(MeteredFailure::ReportMismatch));
        }
    }
}

#[test]
fn reassembles_interleaved_calls_before_validating_arguments() {
    let first = r#""choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_a","type":"function","function":{"name":"inspect_source","arguments":"{\"path\":\"src/"}},{"index":1,"id":"call_b","type":"function","function":{"name":"suggest_search","arguments":"{\"query\":\"test"}}]}}]"#;
    let second = r#""choices":[{"index":0,"delta":{"tool_calls":[{"index":1,"function":{"arguments":"ing\"}"}}]}}]"#;
    let third = r#""choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"lib.rs\"}"}}]},"finish_reason":"tool_calls"}]"#;
    let raw = wire(&[first, second, third, USAGE_CHUNK]);
    let normalized = normalize(&raw, Capability::StructuredTools).unwrap();
    let response = Stream::new(ATTEMPT.request_id, Capability::StructuredTools, LIMITS)
        .consume_ndjson(normalized.as_slice(), || false)
        .unwrap();
    assert_eq!(
        response.proposals,
        [
            Proposal::Tool {
                name: "inspect_source".into(),
                arguments: vec![ToolArgument {
                    name: "path".into(),
                    value: "src/lib.rs".into()
                }]
                .into(),
            },
            Proposal::Tool {
                name: "suggest_search".into(),
                arguments: vec![ToolArgument {
                    name: "query".into(),
                    value: "testing".into()
                }]
                .into(),
            },
        ]
    );
    assert!(normalize(&raw, Capability::Text).is_err());
    assert!(normalize(
        &raw.replace("call_b", "call_a"),
        Capability::StructuredTools
    )
    .is_err());
    assert!(normalize(
        &raw.replace("inspect_source", "unknown_tool"),
        Capability::StructuredTools
    )
    .is_err());
    assert!(normalize(
        &raw.replace("lib.rs", r#"lib.rs\",\"path\":\"x"#),
        Capability::StructuredTools
    )
    .is_err());
}

#[test]
fn rejects_incomplete_inconsistent_and_non_success_responses() {
    let text = r#""choices":[{"index":0,"delta":{"content":"example"}}]"#;
    let valid = wire(&[text, STOP_CHUNK, USAGE_CHUNK]);
    let changed_id = valid.replacen("ch_1", "ch_unexpected", 1);
    for (input, expected) in [
        (wire(&[text, STOP_CHUNK]), Failure::Incomplete),
        (
            valid.replace("data: [DONE]\r\n\r\n", ""),
            Failure::Incomplete,
        ),
        (
            format!("{valid}data: [DONE]\r\n\r\n"),
            Failure::AfterTerminal,
        ),
        (valid.replace(MODEL, "unconfigured"), Failure::Correlation),
        (changed_id, Failure::Correlation),
        (
            valid.replace(r#""stop""#, r#""length""#),
            Failure::ProviderError,
        ),
        (
            valid.replace(r#""stop""#, r#""content_filter""#),
            Failure::ProviderError,
        ),
        (
            valid.replace(r#""total_tokens":16"#, r#""total_tokens":15"#),
            Failure::Malformed,
        ),
        (
            valid.replace(r#""index":0"#, r#""index":0,"index":0"#),
            Failure::Malformed,
        ),
        (wire(&[text, USAGE_CHUNK, STOP_CHUNK]), Failure::Malformed),
        (
            wire(&[text, STOP_CHUNK, USAGE_CHUNK, USAGE_CHUNK]),
            Failure::AfterTerminal,
        ),
        (
            wire(&[r#""choices":[{"index":0,"delta":{"refusal":"refused"}}]"#]),
            Failure::ProviderError,
        ),
    ] {
        assert_eq!(
            normalize(&input, Capability::Text),
            Err(expected),
            "{input}"
        );
    }
}

#[test]
fn bounds_partial_sse_and_observes_cancellation() {
    let oversized = format!("data: {}", "x".repeat(MAX_EVENT_BYTES));
    assert_eq!(
        normalize(&oversized, Capability::Text),
        Err(Failure::Budget)
    );
    let raw = wire(&[
        r#""choices":[{"index":0,"delta":{"content":"example"}}]"#,
        STOP_CHUNK,
        USAGE_CHUNK,
    ]);
    let mut checks = 0;
    let result = normalize_chat_completions(
        raw.as_bytes(),
        ATTEMPT,
        MODEL,
        Capability::Text,
        LIMITS,
        || {
            checks += 1;
            checks == 6
        },
    );
    assert_eq!(result, Err(Failure::Cancelled));
}
