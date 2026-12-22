//! Operator-owned first-administrator maintenance session.

use std::io::{self, BufRead, Read, Write};

use writ_approval::listener::Limits;
use writ_broker::human::SubjectId;
use writ_broker::writ_kernel::json::{self, Digest, Value};
use writ_ledger_sqlite::SqliteLedger;

use super::{browser, BootstrapError, BootstrapProfile, PendingBootstrap};
use crate::config::ServiceConfig;

const MAX_BEGIN_BYTES: usize = 4096;

/// Failure to complete a private maintenance session.
#[derive(Debug)]
pub enum MaintenanceError {
    /// A bounded input record was malformed or absent.
    Input,
    /// The private operator channel could not be read or written.
    Channel(io::Error),
    /// The exclusive ledger or ceremony refused the operation.
    Ceremony(BootstrapError),
    /// The administrator enrollment commit may have succeeded. Reconcile the stopped ledger.
    EnrollmentOutcomeUnknown,
    /// The sequence committed but its acknowledgment could not be delivered.
    AcknowledgmentLost,
}

/// Run a single first-administrator ceremony over a private operator channel.
/// The caller must check the configured service identity before entering this
/// function. Only the caller can transfer the browser assets to the operator
/// browser at the configured origin and return its registration response.
pub fn run(
    config: &ServiceConfig,
    input: impl BufRead,
    output: impl Write,
) -> Result<(), MaintenanceError> {
    run_for_profile(BootstrapProfile::Service, config, input, output)
}

/// Perform the same stopped-owner operation on the selected ledger profile.
pub fn run_for_profile(
    profile: BootstrapProfile,
    config: &ServiceConfig,
    mut input: impl BufRead,
    mut output: impl Write,
) -> Result<(), MaintenanceError> {
    let begin = record(&mut input, MAX_BEGIN_BYTES)?;
    let (subject, linked) = parse_begin(&begin).ok_or(MaintenanceError::Input)?;
    let pending = PendingBootstrap::begin_for_profile(profile, config, &subject, linked)
        .map_err(MaintenanceError::Ceremony)?;
    let page = pending.browser_page().map_err(MaintenanceError::Ceremony)?;
    let headers = Value::Obj(
        browser::HEADERS
            .iter()
            .map(|(name, value)| ((*name).to_owned(), json::s(value)))
            .collect(),
    );
    send(
        &mut output,
        &json::obj([
            ("contract", json::s("writ-bootstrap-browser/1")),
            ("origin", json::s(&pending.origin)),
            ("page", json::s(&page)),
            ("script", json::s(browser::SCRIPT)),
            ("headers", headers),
        ]),
    )?;

    let response = record(&mut input, Limits::default().max_body_bytes)?;
    let sequence = pending.finish(&response).map_err(finish_error)?;
    send(
        &mut output,
        &json::obj([
            ("contract", json::s("writ-bootstrap-result/1")),
            ("sequence", json::s(&sequence.to_string())),
        ]),
    )
    .map_err(|_| MaintenanceError::AcknowledgmentLost)
}

/// Inspect the committed bootstrap sequence for the expected subject while
/// the service is stopped. The issuer is taken from the configured approval
/// channel. The caller must first check the service identity.
pub fn status(
    config: &ServiceConfig,
    input: impl BufRead,
    output: impl Write,
) -> Result<(), MaintenanceError> {
    status_for_profile(BootstrapProfile::Service, config, input, output)
}

/// Perform the same stopped-owner operation on the selected ledger profile.
pub fn status_for_profile(
    profile: BootstrapProfile,
    config: &ServiceConfig,
    mut input: impl BufRead,
    mut output: impl Write,
) -> Result<(), MaintenanceError> {
    let request = record(&mut input, MAX_BEGIN_BYTES)?;
    let expected = json::parse(&request).map_err(|_| MaintenanceError::Input)?;
    let subject = parse_expected_subject(&expected).ok_or(MaintenanceError::Input)?;
    let approval = config
        .approval
        .as_ref()
        .ok_or(MaintenanceError::Ceremony(BootstrapError::ApprovalDisabled))?;
    let subject = SubjectId::new(&approval.subject_issuer, subject);
    let sequence = match profile {
        BootstrapProfile::Service => SqliteLedger::bootstrap_sequence(&config.ledger, &subject),
        BootstrapProfile::GovernedWaivers => {
            SqliteLedger::governed_waiver_bootstrap_sequence(&config.ledger, &subject)
        }
    }
    .map_err(|error| MaintenanceError::Ceremony(BootstrapError::Store(error)))?;
    send(
        &mut output,
        &json::obj([
            ("contract", json::s("writ-bootstrap-status-result/1")),
            (
                "request_digest",
                json::s(Digest::of_bytes(&request).as_str()),
            ),
            (
                "sequence",
                sequence.map_or(Value::Null, |sequence| json::s(&sequence.to_string())),
            ),
        ]),
    )
}

fn parse_expected_subject(value: &Value) -> Option<&str> {
    let fields = value.as_obj()?;
    if fields.len() != 2 || fields.get("contract")?.as_str()? != "writ-bootstrap-status/1" {
        return None;
    }
    fields
        .get("subject")?
        .as_str()
        .filter(|subject| !subject.is_empty())
}

fn finish_error(error: BootstrapError) -> MaintenanceError {
    match error {
        BootstrapError::EnrollmentTransaction(failure) if failure.outcome_unknown => {
            MaintenanceError::EnrollmentOutcomeUnknown
        }
        error => MaintenanceError::Ceremony(error),
    }
}

fn record(input: &mut impl BufRead, max_bytes: usize) -> Result<Vec<u8>, MaintenanceError> {
    let mut bytes = Vec::new();
    input
        .take((max_bytes + 1) as u64)
        .read_until(b'\n', &mut bytes)
        .map_err(MaintenanceError::Channel)?;
    if bytes.pop() != Some(b'\n') || bytes.is_empty() {
        return Err(MaintenanceError::Input);
    }
    Ok(bytes)
}

fn send(output: &mut impl Write, value: &Value) -> Result<(), MaintenanceError> {
    let serialized = json::canonical(value).map_err(|_| MaintenanceError::Input)?;
    writeln!(output, "{serialized}").map_err(MaintenanceError::Channel)?;
    output.flush().map_err(MaintenanceError::Channel)
}

fn parse_begin(bytes: &[u8]) -> Option<(String, Vec<SubjectId>)> {
    let value = json::parse(bytes).ok()?;
    let fields = value.as_obj()?;
    if fields.len() != 3 || fields.get("contract")?.as_str()? != "writ-bootstrap-begin/1" {
        return None;
    }
    let subject = fields.get("subject")?.as_str()?;
    if subject.is_empty() {
        return None;
    }
    let Value::Arr(links) = fields.get("linked_identities")? else {
        return None;
    };
    let links = links
        .iter()
        .map(|link| {
            let link = link.as_obj()?;
            if link.len() != 2 {
                return None;
            }
            let identity = SubjectId::new(
                link.get("issuer")?.as_str()?,
                link.get("subject")?.as_str()?,
            );
            identity.is_well_formed().then_some(identity)
        })
        .collect::<Option<Vec<_>>>()?;
    Some((subject.to_owned(), links))
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;
    use writ_broker::store::{StoreError, TxFailure, TxStage};

    #[test]
    fn distinguishes_uncertain_enrollment_from_other_ceremony_failures() {
        let error = || StoreError::Unavailable {
            category: "bootstrap".into(),
            code: "SQLITE_IOERR".into(),
        };
        let unknown = || TxFailure::commit_unknown(error());
        assert!(matches!(
            finish_error(BootstrapError::EnrollmentTransaction(unknown())),
            MaintenanceError::EnrollmentOutcomeUnknown
        ));
        assert!(matches!(
            finish_error(BootstrapError::EnrollmentTransaction(TxFailure::new(
                TxStage::Body,
                error(),
            ))),
            MaintenanceError::Ceremony(BootstrapError::EnrollmentTransaction(_))
        ));
        assert!(matches!(
            finish_error(BootstrapError::Transaction(unknown())),
            MaintenanceError::Ceremony(BootstrapError::Transaction(_))
        ));
    }

    #[test]
    fn begin_requires_exact_explicit_identity_fields() {
        let (subject, links) = parse_begin(
            br#"{"contract":"writ-bootstrap-begin/1","subject":"operator","linked_identities":[{"issuer":"realm","subject":"identity"}]}"#,
        )
        .unwrap();
        assert_eq!(subject, "operator");
        assert_eq!(links, [SubjectId::new("realm", "identity")]);

        for invalid in [
            r#"{"contract":"writ-bootstrap-begin/1","subject":"operator"}"#,
            r#"{"contract":"writ-bootstrap-begin/1","subject":"operator","linked_identities":[],"origin":"http://localhost:1234"}"#,
            r#"{"contract":"writ-bootstrap-begin/1","subject":"operator","linked_identities":[{"issuer":"","subject":"identity"}]}"#,
            r#"{"contract":"writ-bootstrap-begin/1","subject":"operator","subject":"other","linked_identities":[]}"#,
        ] {
            assert!(parse_begin(invalid.as_bytes()).is_none());
        }
    }

    #[test]
    fn status_requires_explicit_subject_and_uses_the_configured_issuer() {
        let exact =
            json::parse(br#"{"contract":"writ-bootstrap-status/1","subject":"operator"}"#).unwrap();
        assert_eq!(parse_expected_subject(&exact), Some("operator"));
        for invalid in [
            r#"{"contract":"writ-bootstrap-status/1","subject":""}"#,
            r#"{"contract":"writ-bootstrap-status/1","subject":"operator","issuer":"other"}"#,
            r#"{"contract":"writ-bootstrap-begin/1","subject":"operator"}"#,
        ] {
            assert_eq!(
                parse_expected_subject(&json::parse(invalid.as_bytes()).unwrap()),
                None
            );
        }
    }

    #[test]
    fn private_channel_reads_exactly_one_bounded_line_at_a_time() {
        let mut available = &b"abcd\nsecond\n"[..];
        assert_eq!(record(&mut available, 4).unwrap(), b"abcd");
        assert_eq!(record(&mut available, 6).unwrap(), b"second");

        for invalid in [&b""[..], b"\n", b"abcd", b"abcde\n"] {
            let mut available = invalid;
            assert!(matches!(
                record(&mut available, 4),
                Err(MaintenanceError::Input)
            ));
        }
    }
}
