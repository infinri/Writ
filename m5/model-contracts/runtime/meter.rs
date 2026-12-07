//! Exact attempt lookup and final-charge response for the independent meter.

use writ_kernel::json::{self, Map, Value};

use crate::{
    config::valid_identifier,
    stream::{TransportAttempt, Usage},
};

#[cfg(target_os = "linux")]
pub use crate::local::{
    serve_bound_meter_ingest, serve_bound_meter_lookup, serve_meter_ingest, serve_meter_lookup,
    submit_bound_meter_charge, submit_meter_charge,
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
        Self::decode_bound(bytes, None)
    }

    pub(crate) fn decode_bound(
        bytes: &[u8],
        namespace: Option<&str>,
    ) -> Result<Self, ProtocolError> {
        let document = document(bytes)?;
        let value = document.as_obj().ok_or(ProtocolError::Schema)?;
        let lookup = Self::from_fields(value)?;
        if *value != lookup_message_for(lookup.attempt(), namespace)? {
            return Err(ProtocolError::Schema);
        }
        Ok(lookup)
    }

    fn from_fields(value: &Map) -> Result<Self, ProtocolError> {
        Ok(Self {
            request_id: text(value, "request_id")?.into(),
            provider_id: text(value, "provider_id")?.into(),
            sequence: count(value, "attempt")?,
        })
    }

    pub fn attempt(&self) -> TransportAttempt<'_> {
        TransportAttempt {
            request_id: &self.request_id,
            provider_id: &self.provider_id,
            sequence: self.sequence,
        }
    }
}

/// An exact-attempt reading supplied by the independent usage producer.
///
/// Decoding validates the wire representation. The receiving transport must
/// authenticate the producer before making a reading eligible for storage.
#[derive(Debug, PartialEq, Eq)]
pub struct FinalCharge {
    lookup: Lookup,
    usage: Usage,
}

impl FinalCharge {
    pub fn decode(bytes: &[u8]) -> Result<Self, ProtocolError> {
        Self::decode_bound(bytes, None)
    }

    pub(crate) fn decode_bound(
        bytes: &[u8],
        namespace: Option<&str>,
    ) -> Result<Self, ProtocolError> {
        let document = document(bytes)?;
        let value = document.as_obj().ok_or(ProtocolError::Schema)?;
        let lookup = Lookup::from_fields(value)?;
        let usage = usage_from_fields(value, lookup.attempt(), namespace)?;
        Ok(Self { lookup, usage })
    }

    pub fn attempt(&self) -> TransportAttempt<'_> {
        self.lookup.attempt()
    }

    pub fn usage(&self) -> Usage {
        self.usage
    }
}

/// Encode only a final charge recorded by the independent meter.
pub fn final_charge(attempt: TransportAttempt<'_>, usage: Usage) -> Result<String, ProtocolError> {
    Ok(Value::Obj(charge_message(attempt, usage)?).to_json_text())
}

#[cfg(any(target_os = "linux", test))]
pub(crate) fn lookup_message(attempt: TransportAttempt<'_>) -> Result<Map, ProtocolError> {
    lookup_message_for(attempt, None)
}

pub(crate) fn lookup_message_for(
    attempt: TransportAttempt<'_>,
    namespace: Option<&str>,
) -> Result<Map, ProtocolError> {
    if !valid_request_id(attempt.request_id)
        || !valid_identifier(attempt.provider_id)
        || attempt.sequence == 0
    {
        return Err(ProtocolError::Identity);
    }
    let sequence = integer(attempt.sequence).ok_or(ProtocolError::Identity)?;
    let mut message = Map::from([
        (
            "version".into(),
            Value::Int(if namespace.is_some() { 2 } else { 1 }),
        ),
        ("request_id".into(), Value::Str(attempt.request_id.into())),
        ("provider_id".into(), Value::Str(attempt.provider_id.into())),
        ("attempt".into(), sequence),
    ]);
    if let Some(namespace) = namespace {
        if !valid_identifier(namespace) {
            return Err(ProtocolError::Identity);
        }
        message.insert("namespace".into(), Value::Str(namespace.into()));
    }
    Ok(message)
}

pub fn read_charge(bytes: &[u8], attempt: TransportAttempt<'_>) -> Result<Usage, ProtocolError> {
    let document = document(bytes)?;
    let value = document.as_obj().ok_or(ProtocolError::Schema)?;
    usage_from_fields(value, attempt, None)
}

#[cfg(target_os = "linux")]
pub(crate) fn read_bound_charge(
    bytes: &[u8],
    attempt: TransportAttempt<'_>,
    namespace: &str,
) -> Result<Option<Usage>, ProtocolError> {
    let document = document(bytes)?;
    let value = document.as_obj().ok_or(ProtocolError::Schema)?;
    if *value == lookup_message_for(attempt, Some(namespace))? {
        return Ok(None);
    }
    usage_from_fields(value, attempt, Some(namespace)).map(Some)
}

#[cfg(target_os = "linux")]
pub(crate) fn bound_charge(
    attempt: TransportAttempt<'_>,
    namespace: &str,
    usage: Option<Usage>,
) -> Result<String, ProtocolError> {
    let message = match usage {
        Some(usage) => charge_message_for(attempt, usage, Some(namespace))?,
        None => lookup_message_for(attempt, Some(namespace))?,
    };
    Ok(Value::Obj(message).to_json_text())
}

fn usage_from_fields(
    value: &Map,
    attempt: TransportAttempt<'_>,
    namespace: Option<&str>,
) -> Result<Usage, ProtocolError> {
    let usage = Usage {
        input_tokens: count(value, "input_tokens")?,
        output_tokens: count(value, "output_tokens")?,
    };
    if *value != charge_message_for(attempt, usage, namespace)? {
        return Err(ProtocolError::Schema);
    }
    Ok(usage)
}

fn charge_message(attempt: TransportAttempt<'_>, usage: Usage) -> Result<Map, ProtocolError> {
    charge_message_for(attempt, usage, None)
}

fn charge_message_for(
    attempt: TransportAttempt<'_>,
    usage: Usage,
    namespace: Option<&str>,
) -> Result<Map, ProtocolError> {
    let mut value = lookup_message_for(attempt, namespace)?;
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

#[cfg(all(target_os = "linux", test))]
mod listener_tests {
    use super::*;
    use std::{
        io::{self, Read, Write},
        net::Shutdown,
        os::unix::net::UnixStream,
        time::Duration,
    };

    fn attempt() -> TransportAttempt<'static> {
        TransportAttempt {
            request_id: "req",
            provider_id: "provider",
            sequence: 1,
        }
    }

    #[test]
    fn refuses_untrusted_clients_and_inexact_requests_before_lookup() {
        let uid = rustix::process::geteuid().as_raw();
        let request = Value::Obj(lookup_message(attempt()).unwrap()).to_json_text();
        for (client_uid, payload, half_close, expected) in [
            (
                uid.wrapping_add(1),
                String::new(),
                false,
                io::ErrorKind::PermissionDenied,
            ),
            (uid, request.clone(), true, io::ErrorKind::InvalidData),
            (
                uid,
                format!("{request}\n{{}}\n"),
                true,
                io::ErrorKind::InvalidData,
            ),
            (uid, format!("{request}\n"), false, io::ErrorKind::TimedOut),
            (
                uid,
                " ".repeat(MAX_METER_BYTES + 2),
                false,
                io::ErrorKind::InvalidData,
            ),
        ] {
            let (mut client, server) = UnixStream::pair().unwrap();
            client.write_all(payload.as_bytes()).unwrap();
            if half_close {
                client.shutdown(Shutdown::Write).unwrap();
            }
            let error = serve_meter_lookup(server, client_uid, Duration::from_millis(90), |_| {
                panic!("malformed lookup must not reach storage")
            })
            .unwrap_err();
            assert_eq!(error.kind(), expected);
        }
    }

    #[test]
    fn verified_zero_reply_is_distinct_from_missing_or_mismatched_charge() {
        let uid = rustix::process::geteuid().as_raw();
        let request = Value::Obj(lookup_message(attempt()).unwrap()).to_json_text();
        let correct = final_charge(attempt(), Usage::default()).unwrap();
        let mismatched = final_charge(
            TransportAttempt {
                sequence: 2,
                ..attempt()
            },
            Usage::default(),
        )
        .unwrap();
        for (reply, expected) in [
            (None, Ok("")),
            (Some(correct.clone()), Ok(correct.as_str())),
            (Some(mismatched), Err(io::ErrorKind::InvalidData)),
        ] {
            let (mut client, server) = UnixStream::pair().unwrap();
            writeln!(client, "{request}").unwrap();
            client.shutdown(Shutdown::Write).unwrap();
            let result = serve_meter_lookup(server, uid, Duration::from_secs(1), |lookup| {
                assert_eq!(lookup.attempt(), attempt());
                Ok(reply)
            });
            let mut response = String::new();
            client.read_to_string(&mut response).unwrap();
            assert_eq!(result.map_err(|error| error.kind()), expected.map(|_| ()));
            assert_eq!(response, expected.unwrap_or_default());
        }
    }

    #[test]
    fn producer_checks_the_meter_identity_and_exact_acknowledgment() {
        let uid = rustix::process::geteuid().as_raw();
        let timeout = Duration::from_secs(1);
        let (producer, mut meter) = UnixStream::pair().unwrap();
        assert_eq!(
            submit_meter_charge(
                producer,
                uid.wrapping_add(1),
                timeout,
                attempt(),
                Usage::default()
            )
            .unwrap_err()
            .kind(),
            io::ErrorKind::PermissionDenied
        );
        let mut bytes = Vec::new();
        meter.read_to_end(&mut bytes).unwrap();
        assert!(bytes.is_empty());

        let (producer, mut meter) = UnixStream::pair().unwrap();
        let peer = std::thread::spawn(move || {
            let mut request = Vec::new();
            meter.read_to_end(&mut request).unwrap();
            let submitted = FinalCharge::decode(request.strip_suffix(b"\n").unwrap()).unwrap();
            assert_eq!(submitted.attempt(), attempt());
            let different = TransportAttempt {
                sequence: 2,
                ..attempt()
            };
            meter
                .write_all(
                    final_charge(different, submitted.usage())
                        .unwrap()
                        .as_bytes(),
                )
                .unwrap();
        });
        assert_eq!(
            submit_meter_charge(producer, uid, timeout, attempt(), Usage::default())
                .unwrap_err()
                .kind(),
            io::ErrorKind::InvalidData
        );
        peer.join().unwrap();
    }
}
