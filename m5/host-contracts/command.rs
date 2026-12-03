//! Agent-side generic CLI command execution against an already selected host endpoint.

#![forbid(unsafe_code)]

use std::ffi::OsStr;
use std::io;
use std::os::unix::net::UnixStream;
use std::time::Duration;

use writ_host_adapter::{cli_create_command, InputError};
use writ_kernel::json::{self, Value};
use writ_service::client::{
    self, ReadbackError, ReceiptStatus, Submission, SubmitError, Uncertainty,
};

/// The installed entry point supplies the trusted service identity and the
/// selected endpoint. Command arguments cannot override either of them.
pub struct HostCommand {
    service_uid: u32,
    exchange_timeout: Duration,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    InvalidCommand(InputError),
    Unavailable(io::ErrorKind),
    NotSubmitted(SubmitError),
    Receipt {
        receipt_id: String,
        idempotency_key: String,
    },
    Uncertain {
        reason: Uncertainty,
        idempotency_key: String,
    },
    Status(Result<ReceiptStatus, ReadbackError>),
}

impl Outcome {
    /// Render the local command result without internal transport diagnostics.
    /// Uncertain submissions retain the exact key for a separate readback.
    pub fn report(&self) -> Value {
        let (outcome, details) = match self {
            Self::InvalidCommand(_) => ("invalid_command", vec![]),
            Self::Unavailable(_) => ("endpoint_unavailable", vec![]),
            Self::NotSubmitted(error) => {
                let reason = match error {
                    SubmitError::InvalidInput => "invalid_input",
                    SubmitError::Peer => "peer_identity",
                    SubmitError::Write(_) => "write_failed",
                };
                ("not_submitted", vec![("reason", json::s(reason))])
            }
            Self::Receipt {
                receipt_id,
                idempotency_key,
            } => (
                "receipt",
                vec![
                    ("receipt_id", json::s(receipt_id)),
                    ("idempotency_key", json::s(idempotency_key)),
                ],
            ),
            Self::Uncertain {
                reason,
                idempotency_key,
            } => {
                let reason = match reason {
                    Uncertainty::Write(_) => "partial_write",
                    Uncertainty::Read(_) => "reply_unavailable",
                    Uncertainty::ServiceCode(_) => "service_code_without_receipt",
                    Uncertainty::Reply => "invalid_reply",
                };
                (
                    "submission_uncertain",
                    vec![
                        ("reason", json::s(reason)),
                        ("idempotency_key", json::s(idempotency_key)),
                    ],
                )
            }
            Self::Status(Ok(status)) => {
                let status = match status {
                    ReceiptStatus::Missing => Value::Null,
                    ReceiptStatus::Reserved => json::s("reserved"),
                    ReceiptStatus::Dispatched => json::s("dispatched"),
                    ReceiptStatus::UnknownReconcile => json::s("unknown_reconcile"),
                    ReceiptStatus::ObservedSuccess => json::s("observed_success"),
                    ReceiptStatus::ObservedFailure => json::s("observed_failure"),
                };
                ("receipt_status", vec![("status", status)])
            }
            Self::Status(Err(error)) => {
                let reason = match error {
                    ReadbackError::InvalidInput => "invalid_input",
                    ReadbackError::Peer => "peer_identity",
                    ReadbackError::Write(_) => "write_failed",
                    ReadbackError::Read(_) => "reply_unavailable",
                    ReadbackError::Refused(_) => "service_refused",
                    ReadbackError::Reply => "invalid_reply",
                };
                ("readback_failed", vec![("reason", json::s(reason))])
            }
        };
        Value::Obj(
            [
                ("contract", json::s("writ-host-command-result/1")),
                ("outcome", json::s(outcome)),
            ]
            .into_iter()
            .chain(details)
            .map(|(key, value)| (key.to_owned(), value))
            .collect(),
        )
    }

    /// Exit status for a command that has successfully published its report.
    /// Zero for a receipt or successful readback describes the exchange.
    /// Consumers must inspect the report to learn a receipt's state.
    pub fn exit_code(&self) -> u8 {
        match self {
            Self::Receipt { .. } | Self::Status(Ok(_)) => 0,
            Self::InvalidCommand(_) => 2,
            Self::Uncertain { .. } => 3,
            _ => 1,
        }
    }
}

impl HostCommand {
    /// Configure the command using installation-owned settings.
    pub fn new(service_uid: u32, exchange_timeout: Duration) -> Option<Self> {
        (service_uid != 0 && !exchange_timeout.is_zero()).then_some(Self {
            service_uid,
            exchange_timeout,
        })
    }

    /// Execute one command. The trusted caller opens a fresh connection under
    /// its connection policy. Each operation authenticates that connection
    /// before writing. An uncertain submission and absent status never cause
    /// an automatic resubmission.
    pub fn run(
        &self,
        args: &[&OsStr],
        connect: impl FnOnce() -> io::Result<UnixStream>,
    ) -> Outcome {
        match args {
            [command, flag, key]
                if *command == "receipt-status" && *flag == "--idempotency-key" =>
            {
                let Some(key) = key.to_str().filter(|key| {
                    !key.is_empty()
                        && key.len() <= 200
                        && key.bytes().all(|byte| byte.is_ascii_graphic())
                }) else {
                    return Outcome::InvalidCommand(InputError::Malformed);
                };
                let stream = match connect() {
                    Ok(stream) => stream,
                    Err(error) => return Outcome::Unavailable(error.kind()),
                };
                Outcome::Status(client::receipt_status(
                    stream,
                    self.service_uid,
                    key,
                    self.exchange_timeout,
                ))
            }
            [command, ..] if *command == "receipt-status" => {
                Outcome::InvalidCommand(InputError::Malformed)
            }
            _ => {
                let command = match cli_create_command(args) {
                    Ok(command) => command,
                    Err(error) => return Outcome::InvalidCommand(error),
                };
                let stream = match connect() {
                    Ok(stream) => stream,
                    Err(error) => return Outcome::Unavailable(error.kind()),
                };
                match client::submit_create(
                    stream,
                    self.service_uid,
                    command.request(),
                    self.exchange_timeout,
                ) {
                    Submission::NotSubmitted(error) => Outcome::NotSubmitted(error),
                    Submission::Receipt {
                        receipt_id,
                        idempotency_key,
                    } => Outcome::Receipt {
                        receipt_id,
                        idempotency_key: idempotency_key.to_owned(),
                    },
                    Submission::Uncertain {
                        reason,
                        idempotency_key,
                    } => Outcome::Uncertain {
                        reason,
                        idempotency_key: idempotency_key.to_owned(),
                    },
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;

    use writ_rpc::frame::{read_frame, write_control, Frame, FrameLimits};

    fn args<'a>(values: &[&'a str]) -> Vec<&'a OsStr> {
        values.iter().copied().map(OsStr::new).collect()
    }

    fn setup() -> (HostCommand, UnixStream, UnixStream) {
        let (client, server) = UnixStream::pair().unwrap();
        let uid = writ_hostsys::sock::peer_credentials(&client).unwrap().uid;
        let command = HostCommand::new(uid, Duration::from_secs(2)).unwrap();
        (command, client, server)
    }

    #[test]
    fn reports_keep_receipts_and_status_separate_from_uncertain_submissions() {
        let key = "original-key";
        let uncertain = Outcome::Uncertain {
            reason: Uncertainty::ServiceCode("NOT_READY".into()),
            idempotency_key: key.into(),
        };
        assert_eq!(uncertain.exit_code(), 3);
        assert_eq!(
            uncertain.report(),
            json::parse(br#"{"contract":"writ-host-command-result/1","idempotency_key":"original-key","outcome":"submission_uncertain","reason":"service_code_without_receipt"}"#).unwrap()
        );
        let receipt = Outcome::Receipt {
            receipt_id: "receipt-one".into(),
            idempotency_key: key.into(),
        };
        assert_eq!(receipt.exit_code(), 0);
        assert_eq!(
            receipt.report(),
            json::parse(br#"{"contract":"writ-host-command-result/1","idempotency_key":"original-key","outcome":"receipt","receipt_id":"receipt-one"}"#).unwrap()
        );
        let missing = Outcome::Status(Ok(ReceiptStatus::Missing));
        assert_eq!(missing.exit_code(), 0);
        assert_eq!(
            missing.report(),
            json::parse(br#"{"contract":"writ-host-command-result/1","outcome":"receipt_status","status":null}"#).unwrap()
        );
        assert_eq!(Outcome::Status(Err(ReadbackError::Peer)).exit_code(), 1);
        assert_eq!(
            Outcome::InvalidCommand(InputError::Malformed).exit_code(),
            2
        );
    }

    #[test]
    fn invalid_command_does_not_connect() {
        let (command, _client, _server) = setup();
        for invalid in [
            vec!["receipt-status", "--idempotency-key", "bad key"],
            vec!["receipt-status", "--socket", "/tmp/other.sock"],
            vec!["create-file", "--service-uid", "1000"],
        ] {
            assert_eq!(
                command.run(&args(&invalid), || panic!("invalid command connected")),
                Outcome::InvalidCommand(InputError::Malformed)
            );
        }
    }

    #[test]
    fn status_rejects_wrong_peer_before_disclosing_key() {
        let (command, client, mut server) = setup();
        let wrong =
            HostCommand::new(command.service_uid ^ (1 << 30), command.exchange_timeout).unwrap();
        assert_eq!(
            wrong.run(
                &args(&["receipt-status", "--idempotency-key", "exact-key"]),
                || Ok(client)
            ),
            Outcome::Status(Err(ReadbackError::Peer))
        );
        assert_eq!(server.read(&mut [0u8]).unwrap(), 0);
    }

    #[test]
    fn lost_reply_requires_explicit_status_with_original_key() {
        let (command, client, mut server) = setup();
        let digest = format!("sha256:{}", "a".repeat(64));
        let snapshot = format!("snap-{}", "b".repeat(64));
        let key = "original-key";
        let read_effect = std::thread::spawn(move || {
            let frame = read_frame(&mut server, &FrameLimits::admin()).unwrap();
            let Frame::Control(body) = frame else {
                panic!("expected control frame");
            };
            let body = body.as_obj().unwrap();
            assert_eq!(body["op"].as_str(), Some("effect.request"));
            assert_eq!(body["idempotency_key"].as_str(), Some(key));
        });
        assert_eq!(
            command.run(
                &args(&[
                    "create-file",
                    "--target",
                    "out/result",
                    "--source",
                    "in/source",
                    "--snapshot",
                    &snapshot,
                    "--manifest",
                    &digest,
                    "--content",
                    &digest,
                    "--idempotency-key",
                    key,
                ]),
                || Ok(client)
            ),
            Outcome::Uncertain {
                reason: Uncertainty::Read(writ_rpc::frame::FrameError::Closed),
                idempotency_key: key.into(),
            }
        );
        read_effect.join().unwrap();

        let (client, mut server) = UnixStream::pair().unwrap();
        let read_status = std::thread::spawn(move || {
            let frame = read_frame(&mut server, &FrameLimits::admin()).unwrap();
            let Frame::Control(body) = frame else {
                panic!("expected control frame");
            };
            let body = body.as_obj().unwrap();
            assert_eq!(body.len(), 2);
            assert_eq!(body["op"].as_str(), Some("status.receipt"));
            assert_eq!(body["idempotency_key"].as_str(), Some(key));
            let reply = json::obj([
                ("ok", json::Value::Bool(true)),
                ("status", json::Value::Null),
            ]);
            write_control(&mut server, &reply).unwrap();
            assert_eq!(server.read(&mut [0u8]).unwrap(), 0);
        });
        assert_eq!(
            command.run(&args(&["receipt-status", "--idempotency-key", key]), || {
                Ok(client)
            }),
            Outcome::Status(Ok(ReceiptStatus::Missing))
        );
        read_status.join().unwrap();
    }
}
