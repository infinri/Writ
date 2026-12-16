//! Assertion channel for the disposable PostgreSQL ledger fixture.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use writ_broker::human::*;
use writ_broker::writ_kernel::json::Digest;

/// Test human verifier (test code only): `ok:<credential>` verifies.
struct TestVerifier {
    finished: Option<Arc<AtomicBool>>,
}

static NONCE: AtomicU64 = AtomicU64::new(0);

impl HumanVerifier for TestVerifier {
    fn relying_party(&self) -> writ_broker::human::RelyingParty {
        writ_broker::human::RegistrationVerifier::relying_party(self)
    }

    fn begin(
        &self,
        _subject: &SubjectId,
        _credentials: &ActiveCredentials,
    ) -> Result<CeremonyStart, VerifierError> {
        // Separate test processes exercise several ceremonies in the same database.
        let state = format!(
            "{}-{}-nonce-{}",
            module_path!(),
            std::process::id(),
            NONCE.fetch_add(1, Ordering::SeqCst)
        )
        .into_bytes();
        Ok(CeremonyStart {
            client_options: Vec::new(),
            challenge_digest: Digest::of_bytes(&state),
            state: CeremonyState::from_bytes(state),
        })
    }

    fn finish(
        &self,
        cap: &VerifierCapability,
        state: &CeremonyState,
        response: &[u8],
        credentials: &ActiveCredentials,
    ) -> Result<VerifiedAssertion, VerifierError> {
        let text = std::str::from_utf8(response).map_err(|_| VerifierError::Malformed)?;
        let credential = text
            .strip_prefix("ok:")
            .ok_or(VerifierError::SignatureInvalid)?;
        if !credentials.ids().iter().any(|c| c == credential) {
            return Err(VerifierError::CredentialUnknown);
        }
        if let Some(finished) = &self.finished {
            finished.store(true, Ordering::SeqCst);
        }
        Ok(VerifiedAssertion::new(
            cap,
            credentials.subject().clone(),
            credential,
            true,
            WEBAUTHN_PASSKEY,
            Digest::of_bytes(state.as_bytes()),
            None,
        ))
    }
}

/// The test verifier as the ledger's configured approval channel (M1).
pub fn test_channel() -> Option<ApprovalChannel> {
    test_channel_with_finish_flag(None)
}

pub fn test_channel_with_finish_flag(finished: Option<Arc<AtomicBool>>) -> Option<ApprovalChannel> {
    let v = Arc::new(TestVerifier { finished });
    ApprovalChannel::new(v.clone(), v, "approval-listener")
}

/// Test registration verifier (test code only): the response is the credential id; ES256,
/// user verified.
impl RegistrationVerifier for TestVerifier {
    fn relying_party(&self) -> RelyingParty {
        RelyingParty {
            rp_id: "localhost".into(),
            origin: "http://localhost:8443".into(),
        }
    }

    fn begin_registration(&self, _: &SubjectId) -> Result<RegistrationStart, VerifierError> {
        Err(VerifierError::Unavailable)
    }

    fn finish_registration(
        &self,
        _: &VerifierCapability,
        _: &RegistrationBinding,
        _: &CeremonyState,
        _: &[u8],
    ) -> Result<VerifiedRegistration, VerifierError> {
        Err(VerifierError::Unavailable)
    }
}
