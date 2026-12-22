//! Peer-authenticated exchanges over a connected host endpoint (J-2).
//!
//! The caller supplies the connected Unix socket and obtains the expected
//! service UID from trusted installation configuration.

use std::io::{self, Read, Write};
use std::os::unix::net::UnixStream;
use std::time::{Duration, Instant};

use writ_broker::writ_kernel::json::{self, Value};
use writ_hostsys::sock::{peer_credentials, recv_plain};
use writ_rpc::effect::{CreateWrite, EffectReply};
use writ_rpc::frame::{read_frame, write_control, Frame, FrameError, FrameLimits};
use writ_rpc::{verify_server, PeerCred};

/// A scoped readback observation for the original client idempotency key.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ReceiptStatus {
    /// No matching receipt was visible at readback time.
    Missing,
    /// The broker reserved the receipt.
    Reserved,
    /// The broker dispatched the effect.
    Dispatched,
    /// The broker requires reconciliation before further action.
    UnknownReconcile,
    /// The broker observed the effect succeed.
    ObservedSuccess,
    /// The broker observed the effect fail.
    ObservedFailure,
}

/// Why the scoped readback could not produce a receipt status.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ReadbackError {
    /// The request key or deadline is invalid.
    InvalidInput,
    /// Kernel credentials are unavailable or do not meet J-2's identity rule.
    Peer,
    /// Writing the request failed.
    Write(io::ErrorKind),
    /// Reading a complete control frame failed.
    Read(FrameError),
    /// The endpoint returned a closed external error code.
    Refused(String),
    /// The reply is outside the closed status response contract.
    Reply,
}

/// Read back a receipt through a single-use socket. Authentication precedes
/// any application I/O. The timeout bounds the exchange after connection.
/// Missing or unavailable state supplies no authorization to retry an effect.
pub fn receipt_status(
    stream: UnixStream,
    service_uid: u32,
    idempotency_key: &str,
    timeout: Duration,
) -> Result<ReceiptStatus, ReadbackError> {
    if idempotency_key.is_empty() || idempotency_key.len() > 200 {
        return Err(ReadbackError::InvalidInput);
    }
    let mut channel =
        Exchange::authenticate(stream, service_uid, timeout).map_err(|error| match error {
            SubmitError::Peer => ReadbackError::Peer,
            SubmitError::InvalidInput => ReadbackError::InvalidInput,
            SubmitError::Write(kind) => ReadbackError::Write(kind),
        })?;
    let request = json::obj([
        ("op", json::s("status.receipt")),
        ("idempotency_key", json::s(idempotency_key)),
    ]);
    write_control(&mut channel, &request).map_err(|error| ReadbackError::Write(error.kind()))?;
    let frame = read_frame(&mut channel, &FrameLimits::admin()).map_err(ReadbackError::Read)?;
    let Frame::Control(reply) = frame else {
        return Err(ReadbackError::Reply);
    };
    decode_status(&reply)
}

/// A failure before any operation bytes were written on this connection.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SubmitError {
    /// The request shape or deadline was invalid.
    InvalidInput,
    /// The connected peer did not meet the configured service identity.
    Peer,
    /// Writing the frame failed without any recorded progress.
    Write(io::ErrorKind),
}

/// Why a submission with recorded write progress has an uncertain outcome.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Uncertainty {
    /// Writing failed after part of the frame was sent.
    Write(io::ErrorKind),
    /// A complete control reply could not be read.
    Read(FrameError),
    /// The service returned a bounded external code without a receipt.
    ServiceCode(String),
    /// The response did not match the closed effect reply contract.
    Reply,
}

/// The result of one authenticated create-only transport exchange.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Submission<'a> {
    /// This connection sent no operation bytes.
    NotSubmitted(SubmitError),
    /// The peer issued a receipt identifier for the submitted request.
    Receipt {
        /// The server's identifier.
        receipt_id: String,
        /// Original client key for a separate status readback.
        idempotency_key: &'a str,
    },
    /// The peer may have processed the request. Read back the original key.
    Uncertain {
        /// Reason no valid receipt was available.
        reason: Uncertainty,
        /// Original client key for a separate status readback.
        idempotency_key: &'a str,
    },
}

/// Send one create-only request using a connected Unix socket. The peer is
/// authenticated before any write. The exchange never retries the request.
pub fn submit_create<'a>(
    stream: UnixStream,
    service_uid: u32,
    request: CreateWrite<'a>,
    timeout: Duration,
) -> Submission<'a> {
    let Some(frame) = request.frame() else {
        return Submission::NotSubmitted(SubmitError::InvalidInput);
    };
    let mut channel = match Exchange::authenticate(stream, service_uid, timeout) {
        Ok(channel) => channel,
        Err(error) => return Submission::NotSubmitted(error),
    };
    let idempotency_key = request.idempotency_key;
    let uncertain = |reason| Submission::Uncertain {
        reason,
        idempotency_key,
    };
    if let Err(error) = channel.write_all(&frame) {
        return if channel.wrote {
            uncertain(Uncertainty::Write(error.kind()))
        } else {
            Submission::NotSubmitted(SubmitError::Write(error.kind()))
        };
    }
    match read_frame(&mut channel, &FrameLimits::admin()) {
        Ok(Frame::Control(reply)) => match EffectReply::decode(&reply) {
            Some(EffectReply::Receipt(receipt_id)) => Submission::Receipt {
                receipt_id,
                idempotency_key,
            },
            Some(EffectReply::Error(code)) => uncertain(Uncertainty::ServiceCode(code)),
            None => uncertain(Uncertainty::Reply),
        },
        Ok(Frame::Data(_)) => uncertain(Uncertainty::Reply),
        Err(error) => uncertain(Uncertainty::Read(error)),
    }
}

fn decode_status(reply: &Value) -> Result<ReceiptStatus, ReadbackError> {
    if let Some(EffectReply::Error(code)) = EffectReply::decode(reply) {
        return Err(ReadbackError::Refused(code));
    }
    let fields = reply.as_obj().ok_or(ReadbackError::Reply)?;
    if fields.len() != 2 || fields.get("ok") != Some(&Value::Bool(true)) {
        return Err(ReadbackError::Reply);
    }
    match fields.get("status") {
        Some(Value::Null) => Ok(ReceiptStatus::Missing),
        Some(Value::Str(value)) => match value.as_str() {
            "reserved" => Ok(ReceiptStatus::Reserved),
            "dispatched" => Ok(ReceiptStatus::Dispatched),
            "unknown_reconcile" => Ok(ReceiptStatus::UnknownReconcile),
            "observed_success" => Ok(ReceiptStatus::ObservedSuccess),
            "observed_failure" => Ok(ReceiptStatus::ObservedFailure),
            _ => Err(ReadbackError::Reply),
        },
        _ => Err(ReadbackError::Reply),
    }
}

struct Exchange {
    stream: UnixStream,
    deadline: Instant,
    wrote: bool,
}

impl Exchange {
    fn authenticate(
        stream: UnixStream,
        service_uid: u32,
        timeout: Duration,
    ) -> Result<Self, SubmitError> {
        let deadline = Instant::now()
            .checked_add(timeout)
            .filter(|_| !timeout.is_zero())
            .ok_or(SubmitError::InvalidInput)?;
        let peer = peer_credentials(&stream).map_err(|_| SubmitError::Peer)?;
        if service_uid == 0
            || !verify_server(
                &PeerCred {
                    uid: peer.uid,
                    gid: peer.gid,
                    pid: peer.pid,
                },
                service_uid,
            )
        {
            return Err(SubmitError::Peer);
        }
        Ok(Self {
            stream,
            deadline,
            wrote: false,
        })
    }

    fn remaining(&self) -> io::Result<Duration> {
        let left = self.deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        Ok(left)
    }
}

impl Read for Exchange {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.stream.set_read_timeout(Some(self.remaining()?))?;
        recv_plain(&self.stream, buf)
    }
}

impl Write for Exchange {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.stream.set_write_timeout(Some(self.remaining()?))?;
        let written = self.stream.write(buf)?;
        self.wrote |= written != 0;
        Ok(written)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.stream.flush()
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;

    const TIMEOUT: Duration = Duration::from_secs(2);

    #[test]
    fn wrong_peer_is_closed_without_sending_the_key() {
        let (client, mut server) = UnixStream::pair().unwrap();
        let wrong_uid = peer_credentials(&client).unwrap().uid ^ 1;
        assert_eq!(
            receipt_status(client, wrong_uid, "client-key", TIMEOUT),
            Err(ReadbackError::Peer)
        );
        assert_eq!(server.read(&mut [0u8]).unwrap(), 0);
    }

    #[test]
    fn authenticated_readback_sends_only_the_original_key() {
        let (client, mut server) = UnixStream::pair().unwrap();
        let uid = peer_credentials(&client).unwrap().uid;
        assert_ne!(uid, 0, "run the client tests as an unprivileged user");
        let peer = std::thread::spawn(move || {
            let frame = read_frame(&mut server, &FrameLimits::admin()).unwrap();
            let expected =
                json::parse(br#"{"op":"status.receipt","idempotency_key":"original-key"}"#)
                    .unwrap();
            assert_eq!(frame, Frame::Control(expected));
            let reply = json::parse(br#"{"ok":true,"status":"unknown_reconcile"}"#).unwrap();
            write_control(&mut server, &reply).unwrap();
        });
        assert_eq!(
            receipt_status(client, uid, "original-key", TIMEOUT),
            Ok(ReceiptStatus::UnknownReconcile)
        );
        peer.join().unwrap();
    }

    #[test]
    fn elapsed_exchange_deadline_refuses_both_read_and_write() {
        let (stream, _peer) = UnixStream::pair().unwrap();
        let mut channel = Exchange {
            stream,
            deadline: Instant::now(),
            wrote: false,
        };
        assert_eq!(
            channel.read(&mut [0]).unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        assert_eq!(
            channel.write(&[0]).unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
    }

    fn request() -> CreateWrite<'static> {
        CreateWrite {
            relative_path: "new/file",
            source_path: "old/file",
            snapshot_id: concat!(
                "snap-",
                "aabbccddaabbccddaabbccddaabbccddaabbccddaabbccddaabbccddaabbccdd"
            ),
            manifest_digest: concat!(
                "sha256:",
                "aabbccddaabbccddaabbccddaabbccddaabbccddaabbccddaabbccddaabbccdd"
            ),
            content_digest: concat!(
                "sha256:",
                "aabbccddaabbccddaabbccddaabbccddaabbccddaabbccddaabbccddaabbccdd"
            ),
            idempotency_key: "exact-key",
        }
    }

    #[test]
    fn create_reply_keeps_the_key_for_acknowledgment_or_reconciliation() {
        for (response, expected) in [
            (
                Some(r#"{"ok":true,"receipt_id":"receipt-1"}"#),
                Submission::Receipt {
                    receipt_id: "receipt-1".into(),
                    idempotency_key: "exact-key",
                },
            ),
            (
                Some(r#"{"ok":false,"error":"REQUEST_REFUSED"}"#),
                Submission::Uncertain {
                    reason: Uncertainty::ServiceCode("REQUEST_REFUSED".into()),
                    idempotency_key: "exact-key",
                },
            ),
            (
                Some(r#"{"ok":true,"receipt_id":"receipt-1","state":"unexpected"}"#),
                Submission::Uncertain {
                    reason: Uncertainty::Reply,
                    idempotency_key: "exact-key",
                },
            ),
            (
                None,
                Submission::Uncertain {
                    reason: Uncertainty::Read(FrameError::Closed),
                    idempotency_key: "exact-key",
                },
            ),
        ] {
            let (client, mut server) = UnixStream::pair().unwrap();
            let uid = peer_credentials(&client).unwrap().uid;
            let request = request();
            let peer = std::thread::spawn(move || {
                let Frame::Control(wire) = read_frame(&mut server, &FrameLimits::admin()).unwrap()
                else {
                    return false;
                };
                assert_eq!(
                    wire,
                    json::obj([
                        ("op", json::s("effect.request")),
                        ("action", json::s("fs.write")),
                        ("mode", json::s("create_only")),
                        ("relative_path", json::s(request.relative_path)),
                        ("source_path", json::s(request.source_path)),
                        ("snapshot_id", json::s(request.snapshot_id)),
                        ("manifest_digest", json::s(request.manifest_digest)),
                        ("content_digest", json::s(request.content_digest)),
                        ("idempotency_key", json::s(request.idempotency_key)),
                    ])
                );
                if let Some(response) = response {
                    write_control(&mut server, &json::parse(response.as_bytes()).unwrap()).unwrap();
                }
                true
            });
            assert_eq!(submit_create(client, uid, request, TIMEOUT), expected);
            assert!(peer.join().unwrap());
        }
    }

    #[test]
    fn invalid_create_or_wrong_peer_sends_no_request() {
        let (client, mut server) = UnixStream::pair().unwrap();
        let uid = peer_credentials(&client).unwrap().uid;
        assert_eq!(
            submit_create(
                client,
                uid,
                CreateWrite {
                    relative_path: "../other",
                    ..request()
                },
                TIMEOUT,
            ),
            Submission::NotSubmitted(SubmitError::InvalidInput),
        );
        assert_eq!(server.read(&mut [0u8]).unwrap(), 0);

        let (client, mut server) = UnixStream::pair().unwrap();
        assert_eq!(
            submit_create(client, uid ^ 1, request(), TIMEOUT),
            Submission::NotSubmitted(SubmitError::Peer),
        );
        assert_eq!(server.read(&mut [0u8]).unwrap(), 0);
    }

    #[test]
    fn distinguishes_absent_refused_and_malformed_status() {
        for (wire, expected) in [
            (r#"{"ok":true,"status":null}"#, Ok(ReceiptStatus::Missing)),
            (
                r#"{"ok":false,"error":"LEDGER_UNAVAILABLE"}"#,
                Err(ReadbackError::Refused("LEDGER_UNAVAILABLE".into())),
            ),
            (
                r#"{"ok":true,"status":"future"}"#,
                Err(ReadbackError::Reply),
            ),
            (
                r#"{"ok":true,"status":null,"receipt_id":"other"}"#,
                Err(ReadbackError::Reply),
            ),
        ] {
            assert_eq!(
                decode_status(&json::parse(wire.as_bytes()).unwrap()),
                expected
            );
        }
    }
}
