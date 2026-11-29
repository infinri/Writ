//! Offline decoder for the draft ModelEvent 2.0 tool proposal subset.

use writ_kernel::json::{self, Map, Value};
use writ_model_contract::{Capability, Proposal, ToolArgument};

pub(crate) const MAX_EVENT_BYTES: usize = 64 * 1024;

#[derive(Debug, PartialEq, Eq)]
pub enum ToolEventError {
    Oversized,
    Malformed,
    UnexpectedEvent,
    InvalidProposal,
}

#[derive(Debug, PartialEq, Eq)]
pub struct ToolEvent {
    pub event_id: String,
    pub call_id: String,
    pub proposal: Proposal,
}

/// Decode the tool-proposal event at the stream position expected by the
/// caller. This decoder has no transport, streaming state, or dispatch API.
pub fn decode_tool_event(
    bytes: &[u8],
    expected_request_id: &str,
    expected_sequence: i64,
) -> Result<ToolEvent, ToolEventError> {
    use ToolEventError::{Malformed, Oversized};

    if bytes.len() > MAX_EVENT_BYTES {
        return Err(Oversized);
    }
    let event = parse_object(bytes).ok_or(Malformed)?;
    decode_tool_object(&event, expected_request_id, expected_sequence)
}

pub(crate) fn decode_tool_object(
    event: &Map,
    expected_request_id: &str,
    expected_sequence: i64,
) -> Result<ToolEvent, ToolEventError> {
    use ToolEventError::{InvalidProposal, Malformed, UnexpectedEvent};

    let (kind, event_id) = correlate(event, expected_request_id, expected_sequence)?;
    if kind != "tool_call_proposal" {
        return Err(UnexpectedEvent);
    }
    let call = event.get("call").and_then(Value::as_obj).ok_or(Malformed)?;
    if !valid_optional_metadata(event, &["call"]) || call.len() != 3 {
        return Err(Malformed);
    }
    let call_id = field(call, "call_id")
        .filter(|id| !id.is_empty())
        .ok_or(Malformed)?;
    let name = field(call, "name").ok_or(Malformed)?;
    let arguments = field(call, "arguments_json").ok_or(Malformed)?;
    let mut arguments = parse_object(arguments.as_bytes()).ok_or(InvalidProposal)?;
    if arguments.len() != 1 {
        return Err(InvalidProposal);
    }
    let Some((key, Value::Str(value))) = arguments.pop_first() else {
        return Err(InvalidProposal);
    };
    let proposal = Proposal::Tool {
        name: name.to_owned().into(),
        arguments: vec![ToolArgument {
            name: key.into(),
            value: value.into(),
        }]
        .into(),
    };
    if !proposal.conforms_to(Capability::StructuredTools) {
        return Err(InvalidProposal);
    }
    Ok(ToolEvent {
        event_id: event_id.to_owned(),
        call_id: call_id.to_owned(),
        proposal,
    })
}

pub(crate) fn correlate<'a>(
    event: &'a Map,
    expected_request_id: &str,
    expected_sequence: i64,
) -> Result<(&'a str, &'a str), ToolEventError> {
    use ToolEventError::{Malformed, UnexpectedEvent};
    let [Some(version), Some(kind), Some(request_id)] =
        ["contract_version", "kind", "request_id"].map(|key| field(event, key))
    else {
        return Err(Malformed);
    };
    let Some(Value::Int(sequence)) = event.get("sequence") else {
        return Err(Malformed);
    };
    if request_id.is_empty() || *sequence < 0 {
        return Err(Malformed);
    }
    if version != "2.0" || request_id != expected_request_id || *sequence != expected_sequence {
        return Err(UnexpectedEvent);
    }
    let event_id = field(event, "event_id")
        .filter(|id| !id.is_empty())
        .ok_or(Malformed)?;
    Ok((kind, event_id))
}

pub(crate) fn valid_optional_metadata(event: &Map, populated: &[&str]) -> bool {
    event.iter().all(|(key, value)| match key.as_str() {
        "contract_version" | "kind" | "request_id" | "sequence" | "event_id" => true,
        "call" | "text" | "structured_output" | "usage" | "finish_reason" | "error_code"
        | "retryable" => populated.contains(&key.as_str()) || value == &Value::Null,
        _ => false,
    })
}

pub(crate) fn parse_object(bytes: &[u8]) -> Option<Map> {
    match json::parse(bytes).ok()? {
        Value::Obj(object) => Some(object),
        _ => None,
    }
}

pub(crate) fn field<'a>(object: &'a Map, key: &str) -> Option<&'a str> {
    object.get(key).and_then(Value::as_str)
}

#[cfg(test)]
#[path = "tool_event_tests.rs"]
mod tests;
