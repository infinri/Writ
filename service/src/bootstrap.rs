//! Trusted, offline bootstrap coordinator for an operator-owned service ledger.
//!
//! The caller runs in the ledger's trust boundary while the service is stopped.
//! It presents the creation options to the human in a separately reviewed
//! browser ceremony at the configured approval origin.

use writ_approval::listener::Limits;
use writ_broker::approval_store::{
    BootstrapEnrollment, IssuedRegistration, RegistrationBegin, RegistrationFinish,
    RegistrationLedger,
};
use writ_broker::clock::ClockError;
use writ_broker::human::SubjectId;
use writ_broker::refusal::Refusal;
use writ_broker::store::{StoreError, TxFailure};
use writ_ledger_sqlite::BootstrapSession;

use crate::config::ServiceConfig;
use crate::{approval_channel, Clock};

/// Browser assets for the isolated maintenance ceremony.
pub mod browser;
pub mod maintenance;

/// Select the exact pre-provisioned ledger used for stopped-owner maintenance.
#[derive(Clone, Copy)]
pub enum BootstrapProfile {
    /// The ordinary service ledger.
    Service,
    /// The governed waiver owner ledger.
    GovernedWaivers,
}

/// Failure before or during the bootstrap ceremony.
#[derive(Debug)]
pub enum BootstrapError {
    /// No approval listener configuration is present.
    ApprovalDisabled,
    /// The configured approval channel cannot be constructed.
    ApprovalConfiguration,
    /// Exclusive ownership or ledger configuration failed.
    Store(StoreError),
    /// The persisted host clock is unavailable.
    Clock(ClockError),
    /// A registration or bootstrap policy check refused the operation.
    Refused(Refusal),
    /// The verifier issued browser options that are not UTF-8.
    BrowserOptions,
    /// The browser response is empty or exceeds the approval channel's limit.
    ResponseSize,
    /// A registration transaction failed. This attempted no administrator enrollment.
    Transaction(TxFailure),
    /// The administrator enrollment transaction failed. Its outcome may be unknown.
    EnrollmentTransaction(TxFailure),
}

/// A single pending first-administrator ceremony. Dropping it releases
/// exclusive ledger ownership. The browser can supply only the registration
/// response for the subject, RP, origin and row bound by the service.
pub struct PendingBootstrap {
    session: BootstrapSession,
    clock: Clock,
    subject: SubjectId,
    linked_identities: Vec<SubjectId>,
    registration: IssuedRegistration,
    origin: String,
}

impl PendingBootstrap {
    /// Issue one browser registration against the configured service ledger
    /// using the production passkey verifier and persisted host clock.
    pub fn begin(
        config: &ServiceConfig,
        subject: &str,
        linked_identities: Vec<SubjectId>,
    ) -> Result<Self, BootstrapError> {
        Self::begin_for_profile(
            BootstrapProfile::Service,
            config,
            subject,
            linked_identities,
        )
    }

    fn begin_for_profile(
        profile: BootstrapProfile,
        config: &ServiceConfig,
        subject: &str,
        linked_identities: Vec<SubjectId>,
    ) -> Result<Self, BootstrapError> {
        let approval = config
            .approval
            .as_ref()
            .ok_or(BootstrapError::ApprovalDisabled)?;
        let channel =
            approval_channel(approval).map_err(|_| BootstrapError::ApprovalConfiguration)?;
        let session = match profile {
            BootstrapProfile::Service => BootstrapSession::open(&config.ledger),
            BootstrapProfile::GovernedWaivers => {
                BootstrapSession::open_governed_waivers(&config.ledger)
            }
        }
        .map_err(BootstrapError::Store)?
        .map_err(BootstrapError::Refused)?
        .with_approval_channel(channel)
        .map_err(BootstrapError::Store)?;
        let subject = SubjectId::new(&approval.subject_issuer, subject);
        let clock = session.start_host_clock().map_err(BootstrapError::Clock)?;
        let now = session.observe(&clock).map_err(BootstrapError::Clock)?;
        let registration = session
            .begin_registration(&RegistrationBegin {
                subject: &subject,
                operator: None,
                now,
            })
            .map_err(BootstrapError::Transaction)?
            .map_err(BootstrapError::Refused)?;
        Ok(Self {
            session,
            clock,
            subject,
            linked_identities,
            registration,
            origin: match approval.port {
                80 => "http://localhost".into(),
                port => format!("http://localhost:{port}"),
            },
        })
    }

    /// WebAuthn creation options to present to the human under the
    /// configured approval origin.
    pub fn client_options(&self) -> &[u8] {
        &self.registration.client_options
    }

    /// Render the isolated registration page for this session. Serve it at the
    /// configured origin with the separate script and security headers from
    /// [`browser`]. The page keeps the response in memory for the operator to
    /// return to this same pending maintenance session.
    pub fn browser_page(&self) -> Result<String, BootstrapError> {
        let options = std::str::from_utf8(self.client_options())
            .map_err(|_| BootstrapError::BrowserOptions)?;
        Ok(browser::page(
            &self.origin,
            options,
            Limits::default().max_body_bytes,
        ))
    }

    /// Verify the browser's registration response, then use the stored,
    /// verified credential to enroll the first operator and revoker. Returns
    /// the audited bootstrap sequence. Success and failure both release
    /// ledger ownership.
    pub fn finish(self, response: &[u8]) -> Result<i64, BootstrapError> {
        if response.is_empty() || response.len() > Limits::default().max_body_bytes {
            return Err(BootstrapError::ResponseSize);
        }
        let now = self
            .session
            .observe(&self.clock)
            .map_err(BootstrapError::Clock)?;
        let credential = self
            .session
            .finish_registration(&RegistrationFinish {
                registration_id: &self.registration.registration_id,
                response,
                operator: None,
                now,
            })
            .map_err(BootstrapError::Transaction)?
            .map_err(BootstrapError::Refused)?;
        let now = self
            .session
            .observe(&self.clock)
            .map_err(BootstrapError::Clock)?;
        self.session
            .bootstrap(
                &BootstrapEnrollment {
                    subject: self.subject,
                    credential,
                    linked_identities: self.linked_identities,
                },
                now,
            )
            .map_err(BootstrapError::EnrollmentTransaction)?
            .map_err(BootstrapError::Refused)
    }
}
