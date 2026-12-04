//! OpenAI Chat Completions response translation for data-only SSE.

use std::io::{BufRead, Read};

use writ_kernel::json::{self, Map, Value};
use writ_model_contract::{Capability, ProposalTool, Request};

use crate::{
    stream::{Failure, Limits, Stream, TransportAttempt},
    tool_event::{field, parse_object, MAX_EVENT_BYTES},
};

const MAX_WIRE_BYTES: usize = 8 * 1024 * 1024;
const MAX_WIRE_EVENTS: u32 = 16_384;
const MAX_PROMPT_BYTES: usize = 64 * 1024;

/// Encode a single-choice request for the installation-selected model. The
/// caller owns eligibility and must establish the input count in the agreed
/// provider units before sending these bytes. A byte limit is not a token count.
pub fn chat_completions_body(
    model: &str,
    request: &Request<'_>,
    max_output_tokens: u64,
) -> Result<String, Failure> {
    if !crate::config::valid_identifier(model) {
        return Err(Failure::Correlation);
    }
    if request.prompt.len() > MAX_PROMPT_BYTES {
        return Err(Failure::Budget);
    }
    let output_tokens = i64::try_from(max_output_tokens)
        .ok()
        .filter(|count| (1..=json::MAX_SAFE_INTEGER).contains(count))
        .ok_or(Failure::Budget)?;
    let message = Value::Obj(Map::from([
        ("role".into(), Value::Str("user".into())),
        ("content".into(), Value::Str(request.prompt.into())),
    ]));
    let mut body = Map::from([
        ("model".into(), Value::Str(model.into())),
        ("messages".into(), Value::Arr(vec![message])),
        ("n".into(), Value::Int(1)),
        ("stream".into(), Value::Bool(true)),
        ("max_completion_tokens".into(), Value::Int(output_tokens)),
        (
            "stream_options".into(),
            Value::Obj(Map::from([("include_usage".into(), Value::Bool(true))])),
        ),
    ]);
    if request.capability == Capability::StructuredTools {
        body.insert(
            "tools".into(),
            Value::Arr(ProposalTool::ALL.into_iter().map(function_schema).collect()),
        );
        body.insert("tool_choice".into(), Value::Str("required".into()));
    }
    Ok(Value::Obj(body).to_json_text())
}

fn function_schema(tool: ProposalTool) -> Value {
    let (name, field) = tool.fields();
    let string_field = Map::from([("type".into(), Value::Str("string".into()))]);
    let parameters = Map::from([
        ("type".into(), Value::Str("object".into())),
        (
            "required".into(),
            Value::Arr(vec![Value::Str(field.into())]),
        ),
        ("additionalProperties".into(), Value::Bool(false)),
        (
            "properties".into(),
            Value::Obj(Map::from([(field.into(), Value::Obj(string_field))])),
        ),
    ]);
    Value::Obj(Map::from([
        ("type".into(), Value::Str("function".into())),
        (
            "function".into(),
            Value::Obj(Map::from([
                ("name".into(), Value::Str(name.into())),
                ("strict".into(), Value::Bool(true)),
                ("parameters".into(), Value::Obj(parameters)),
            ])),
        ),
    ]))
}

struct ToolCall {
    id: String,
    name: String,
    arguments: String,
}

/// Translate the body of a successful Chat Completions streaming response.
/// The request must select one choice and set stream_options.include_usage.
/// The caller owns authenticated transport, exact endpoint selection and I/O
/// deadlines. Only the separately authenticated meter may settle usage.
/// Output is returned after successful finish, final usage, [DONE], and EOF.
pub fn normalize_chat_completions(
    mut body: impl BufRead,
    attempt: TransportAttempt<'_>,
    expected_model: &str,
    capability: Capability,
    limits: Limits,
    mut cancelled: impl FnMut() -> bool,
) -> Result<Vec<u8>, Failure> {
    if !(1..=128).contains(&attempt.request_id.len())
        || attempt.request_id.chars().any(char::is_control)
        || !crate::config::valid_identifier(expected_model)
    {
        return Err(Failure::Correlation);
    }
    let mut wire_remaining = MAX_WIRE_BYTES;
    let mut events_remaining = MAX_WIRE_EVENTS;
    let mut event = Vec::new();
    let mut separator = Vec::new();
    let mut response_id = None;
    let mut finished = false;
    let mut usage = None;
    let mut calls = Vec::new();
    let mut output = Output {
        attempt,
        sequence: 0,
        validator: Stream::new(attempt.request_id, capability, limits),
        ndjson: Vec::new(),
    };
    loop {
        events_remaining = events_remaining.checked_sub(1).ok_or(Failure::Budget)?;
        read_line(&mut body, &mut event, &mut wire_remaining, &mut cancelled)?;
        let payload = event.strip_prefix(b"data:").ok_or(Failure::Malformed)?;
        let payload = payload.strip_prefix(b" ").unwrap_or(payload);
        read_line(
            &mut body,
            &mut separator,
            &mut wire_remaining,
            &mut cancelled,
        )?;
        if !separator.is_empty() {
            return Err(Failure::Malformed);
        }
        if payload == b"[DONE]" {
            break;
        }
        if usage.is_some() {
            return Err(Failure::AfterTerminal);
        }
        let chunk = parse_object(payload).ok_or(Failure::Malformed)?;
        if chunk.contains_key("error") {
            return Err(Failure::ProviderError);
        }
        if field(&chunk, "object") != Some("chat.completion.chunk")
            || field(&chunk, "model") != Some(expected_model)
        {
            return Err(Failure::Correlation);
        }
        let id = field(&chunk, "id")
            .filter(|id| (1..=128).contains(&id.len()))
            .ok_or(Failure::Correlation)?;
        match &response_id {
            Some(expected) if expected != id => return Err(Failure::Correlation),
            None => response_id = Some(id.to_owned()),
            _ => {}
        }
        let choices = chunk
            .get("choices")
            .and_then(Value::as_arr)
            .ok_or(Failure::Malformed)?;
        if finished {
            if !choices.is_empty() {
                return Err(Failure::AfterTerminal);
            }
            usage = Some(translate_usage(&chunk)?);
            continue;
        }
        if !matches!(chunk.get("usage"), None | Some(Value::Null)) {
            return Err(Failure::Malformed);
        }
        let [Value::Obj(choice)] = choices else {
            return Err(Failure::Malformed);
        };
        if choice.get("index") != Some(&Value::Int(0)) {
            return Err(Failure::Malformed);
        }
        let delta = choice
            .get("delta")
            .and_then(Value::as_obj)
            .ok_or(Failure::Malformed)?;
        if !matches!(delta.get("role"), None | Some(Value::Null))
            && field(delta, "role") != Some("assistant")
        {
            return Err(Failure::Malformed);
        }
        if delta
            .keys()
            .any(|key| !matches!(key.as_str(), "role" | "content" | "tool_calls" | "refusal"))
        {
            return Err(Failure::Malformed);
        }
        if !matches!(delta.get("refusal"), None | Some(Value::Null)) {
            return Err(Failure::ProviderError);
        }
        if let Some(text) = optional_text(delta, "content")?.filter(|text| !text.is_empty()) {
            if capability != Capability::Text {
                return Err(Failure::Malformed);
            }
            output.push("message_delta", Some(("text", Value::Str(text.into()))))?;
        }
        if let Some(value) = delta
            .get("tool_calls")
            .filter(|value| **value != Value::Null)
        {
            if capability != Capability::StructuredTools {
                return Err(Failure::Malformed);
            }
            append_calls(&mut calls, value, limits.events)?;
        }
        if let Some(reason) = optional_text(choice, "finish_reason")? {
            if !matches!(
                (capability, reason),
                (Capability::Text, "stop") | (Capability::StructuredTools, "tool_calls")
            ) {
                return Err(Failure::ProviderError);
            }
            finished = true;
        }
    }
    if cancelled() {
        return Err(Failure::Cancelled);
    }
    let trailing = body.fill_buf();
    if cancelled() {
        return Err(Failure::Cancelled);
    }
    if !trailing.map_err(|_| Failure::Transport)?.is_empty() {
        return Err(Failure::AfterTerminal);
    }
    let usage = usage.ok_or(Failure::Incomplete)?;
    for call in calls {
        let data = Map::from([
            ("call_id".into(), Value::Str(call.id)),
            ("name".into(), Value::Str(call.name)),
            ("arguments_json".into(), Value::Str(call.arguments)),
        ]);
        output.push("tool_call_proposal", Some(("call", Value::Obj(data))))?;
    }
    output.push("usage", Some(("usage", Value::Obj(usage))))?;
    output.push("completed", None)?;
    output.validator.finish()?;
    Ok(output.ndjson)
}

fn read_line(
    body: &mut impl BufRead,
    line: &mut Vec<u8>,
    remaining: &mut usize,
    cancelled: &mut impl FnMut() -> bool,
) -> Result<(), Failure> {
    if cancelled() {
        return Err(Failure::Cancelled);
    }
    line.clear();
    let max_bytes = (MAX_EVENT_BYTES + 2).min(*remaining);
    let read = body.take((max_bytes + 1) as u64).read_until(b'\n', line);
    if cancelled() {
        return Err(Failure::Cancelled);
    }
    let read = read.map_err(|_| Failure::Transport)?;
    if read > max_bytes {
        return Err(Failure::Budget);
    }
    if line.pop() != Some(b'\n') {
        return Err(Failure::Incomplete);
    }
    if line.last() == Some(&b'\r') {
        line.pop();
    }
    *remaining -= read;
    Ok(())
}

fn optional_text<'a>(map: &'a Map, key: &str) -> Result<Option<&'a str>, Failure> {
    match map.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Str(text)) => Ok(Some(text)),
        _ => Err(Failure::Malformed),
    }
}

fn translate_usage(chunk: &Map) -> Result<Map, Failure> {
    let usage = chunk
        .get("usage")
        .and_then(Value::as_obj)
        .ok_or(Failure::Malformed)?;
    let count = |key| {
        usage
            .get(key)
            .and_then(Value::as_int)
            .filter(|count| *count >= 0)
            .ok_or(Failure::Malformed)
    };
    let input = count("prompt_tokens")?;
    let output = count("completion_tokens")?;
    if input.checked_add(output) != Some(count("total_tokens")?) {
        return Err(Failure::Malformed);
    }
    Ok(Map::from([
        ("input_tokens".into(), Value::Int(input)),
        ("output_tokens".into(), Value::Int(output)),
    ]))
}

fn append_calls(calls: &mut Vec<ToolCall>, value: &Value, event_limit: u32) -> Result<(), Failure> {
    let mut last_index = None;
    for fragment in value.as_arr().ok_or(Failure::Malformed)? {
        let fragment = fragment.as_obj().ok_or(Failure::Malformed)?;
        let index = fragment
            .get("index")
            .and_then(Value::as_int)
            .and_then(|index| usize::try_from(index).ok())
            .filter(|index| *index <= calls.len())
            .ok_or(Failure::Malformed)?;
        if last_index.is_some_and(|last| last >= index) {
            return Err(Failure::Malformed);
        }
        last_index = Some(index);
        let function = fragment
            .get("function")
            .and_then(Value::as_obj)
            .ok_or(Failure::Malformed)?;
        let id = optional_text(fragment, "id")?;
        let kind = optional_text(fragment, "type")?;
        let name = optional_text(function, "name")?;
        let arguments = optional_text(function, "arguments")?.unwrap_or_default();
        if index == calls.len() {
            if index >= event_limit.saturating_sub(2) as usize {
                return Err(Failure::Budget);
            }
            let (Some(id), Some("function"), Some(name)) = (id, kind, name) else {
                return Err(Failure::Malformed);
            };
            if !(1..=128).contains(&id.len()) || !(1..=128).contains(&name.len()) {
                return Err(Failure::Malformed);
            }
            calls.push(ToolCall {
                id: id.into(),
                name: name.into(),
                arguments: String::new(),
            });
        } else if id.is_some() || kind.is_some() || name.is_some() {
            return Err(Failure::Malformed);
        }
        let call = &mut calls[index];
        if arguments.len() > MAX_EVENT_BYTES.saturating_sub(call.arguments.len()) {
            return Err(Failure::Budget);
        }
        call.arguments.push_str(arguments);
    }
    Ok(())
}

struct Output<'a> {
    attempt: TransportAttempt<'a>,
    sequence: u32,
    validator: Stream<'a>,
    ndjson: Vec<u8>,
}

impl Output<'_> {
    fn push(&mut self, kind: &str, payload: Option<(&str, Value)>) -> Result<(), Failure> {
        let mut event = Map::from([
            ("contract_version".into(), Value::Str("2.0".into())),
            (
                "request_id".into(),
                Value::Str(self.attempt.request_id.into()),
            ),
            (
                "event_id".into(),
                Value::Str(format!("{}:{}", self.attempt.sequence, self.sequence)),
            ),
            ("sequence".into(), Value::Int(i64::from(self.sequence))),
            ("kind".into(), Value::Str(kind.into())),
        ]);
        if let Some((key, value)) = payload {
            event.insert(key.into(), value);
        }
        let frame = Value::Obj(event).to_json_text();
        self.validator.push(frame.as_bytes())?;
        self.ndjson.extend_from_slice(frame.as_bytes());
        self.ndjson.push(b'\n');
        self.sequence += 1;
        Ok(())
    }
}

#[cfg(test)]
#[path = "openai_tests.rs"]
mod tests;
