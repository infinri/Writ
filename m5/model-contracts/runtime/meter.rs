//! Exact attempt lookup and final-charge response for the independent meter.

use writ_kernel::json::{self, Map, Value};

use crate::{
    config::valid_identifier,
    stream::{TransportAttempt, Usage},
};

pub(crate) const MAX_METER_BYTES: usize = 4096;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ProtocolError {
    Identity,
    Count,
    Schema,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Lookup {
    request_id: String,
    provider_id: String,
    sequence: u64,
}

impl Lookup {
    /// Decode a complete request body after the transport has bounded and
    /// authenticated it.
    pub fn decode(bytes: &[u8]) -> Result<Self, ProtocolError> {
        let document = document(bytes)?;
        let value = document.as_obj().ok_or(ProtocolError::Schema)?;
        let lookup = Self {
            request_id: text(value, "request_id")?.into(),
            provider_id: text(value, "provider_id")?.into(),
            sequence: count(value, "attempt")?,
        };
        if *value != lookup_message(lookup.attempt())? {
            return Err(ProtocolError::Schema);
        }
        Ok(lookup)
    }

    pub fn attempt(&self) -> TransportAttempt<'_> {
        TransportAttempt {
            request_id: &self.request_id,
            provider_id: &self.provider_id,
            sequence: self.sequence,
        }
    }
}

/// Encode only a final charge recorded by the independent meter.
pub fn final_charge(attempt: TransportAttempt<'_>, usage: Usage) -> Result<String, ProtocolError> {
    Ok(Value::Obj(charge_message(attempt, usage)?).to_json_text())
}

pub(crate) fn lookup_message(attempt: TransportAttempt<'_>) -> Result<Map, ProtocolError> {
    if !valid_request_id(attempt.request_id)
        || !valid_identifier(attempt.provider_id)
        || attempt.sequence == 0
    {
        return Err(ProtocolError::Identity);
    }
    let sequence = integer(attempt.sequence).ok_or(ProtocolError::Identity)?;
    Ok(Map::from([
        ("version".into(), Value::Int(1)),
        ("request_id".into(), Value::Str(attempt.request_id.into())),
        ("provider_id".into(), Value::Str(attempt.provider_id.into())),
        ("attempt".into(), sequence),
    ]))
}

pub fn read_charge(bytes: &[u8], attempt: TransportAttempt<'_>) -> Result<Usage, ProtocolError> {
    let document = document(bytes)?;
    let value = document.as_obj().ok_or(ProtocolError::Schema)?;
    let usage = Usage {
        input_tokens: count(value, "input_tokens")?,
        output_tokens: count(value, "output_tokens")?,
    };
    if *value != charge_message(attempt, usage)? {
        return Err(ProtocolError::Schema);
    }
    Ok(usage)
}

fn charge_message(attempt: TransportAttempt<'_>, usage: Usage) -> Result<Map, ProtocolError> {
    let mut value = lookup_message(attempt)?;
    value.insert(
        "input_tokens".into(),
        integer(usage.input_tokens).ok_or(ProtocolError::Count)?,
    );
    value.insert(
        "output_tokens".into(),
        integer(usage.output_tokens).ok_or(ProtocolError::Count)?,
    );
    Ok(value)
}

pub(crate) fn valid_request_id(id: &str) -> bool {
    (1..=128).contains(&id.len()) && !id.chars().any(char::is_control)
}

pub(crate) fn integer(value: u64) -> Option<Value> {
    i64::try_from(value)
        .ok()
        .filter(|value| *value <= json::MAX_SAFE_INTEGER)
        .map(Value::Int)
}

fn document(bytes: &[u8]) -> Result<Value, ProtocolError> {
    if bytes.len() > MAX_METER_BYTES {
        return Err(ProtocolError::Schema);
    }
    json::parse(bytes).map_err(|_| ProtocolError::Schema)
}

fn text<'a>(map: &'a Map, key: &str) -> Result<&'a str, ProtocolError> {
    map.get(key)
        .and_then(Value::as_str)
        .ok_or(ProtocolError::Schema)
}

fn count(map: &Map, key: &str) -> Result<u64, ProtocolError> {
    map.get(key)
        .and_then(Value::as_int)
        .and_then(|count| u64::try_from(count).ok())
        .ok_or(ProtocolError::Count)
}
