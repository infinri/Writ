//! Scoped result readback for the stopped service ledger in owner-operated trials.

use std::path::Path;

use writ_broker::approval::ApprovalStatus;
use writ_broker::approval_store::ApprovalLedger;
use writ_broker::store::StoreError;
use writ_broker::writ_kernel::{ids, json::Digest, time::Timestamp};
use writ_ledger_sqlite::SqliteLedger;

/// The trusted trial record identity and the fingerprint of its displayed context.
pub struct ExpectedRecord<'a> {
    /// Expected ledger tenant.
    pub tenant: &'a str,
    /// Expected project within the tenant.
    pub project: &'a str,
    /// Exact approval or signoff record identifier.
    pub id: &'a str,
    /// Canonical fingerprint of the expected displayed context.
    pub fingerprint: &'a Digest,
}

impl ExpectedRecord<'_> {
    fn valid(&self) -> bool {
        [self.tenant, self.project, self.id]
            .into_iter()
            .all(ids::is_id)
    }

    fn matches(&self, tenant: &str, project: &str, fingerprint: &Digest) -> bool {
        self.tenant == tenant && self.project == project && self.fingerprint == fingerprint
    }
}

/// The stored signoff result. Credential, subject and ceremony material stays in the ledger.
#[derive(Debug, PartialEq, Eq)]
pub struct SignoffReadback {
    /// Effective expiry recorded when the signoff was issued.
    pub expires_at: Timestamp,
    /// A committed revocation targets this signoff.
    pub revoked: bool,
    /// A promotion consumed this signoff.
    pub consumed: bool,
}

/// Readback by a trusted maintenance caller through the normal exclusive ledger owner lock.
/// An active service or bootstrap session prevents opening this handle. Acquisition
/// advances the ledger's normal owner epoch. Complete readback before making an
/// immutable trial export.
pub struct TrialReadback(SqliteLedger);

impl TrialReadback {
    /// Acquire normal exclusive ownership of the stopped trial ledger.
    pub fn open(ledger: &Path) -> Result<Self, StoreError> {
        SqliteLedger::open(ledger).map(Self)
    }

    /// Read the outcome only when all expected record bindings match inside the owner window.
    /// A malformed, missing or mismatched record yields the same absent result.
    pub fn approval(
        &self,
        expected: ExpectedRecord<'_>,
    ) -> Result<Option<ApprovalStatus>, StoreError> {
        if !expected.valid() {
            return Ok(None);
        }
        let Some((request, status)) = self.0.approval_request(expected.id)? else {
            return Ok(None);
        };
        let fields = request.fields();
        Ok(expected
            .matches(&fields.tenant_id, &fields.project_id, request.fingerprint())
            .then_some(status))
    }

    /// Read only the bound signoff outcome and recorded expiry.
    pub fn signoff(
        &self,
        expected: ExpectedRecord<'_>,
    ) -> Result<Option<SignoffReadback>, StoreError> {
        if !expected.valid() {
            return Ok(None);
        }
        let Some(state) = self.0.signoff(expected.id)? else {
            return Ok(None);
        };
        let fields = state.signoff.fields();
        let fingerprint = state
            .signoff
            .fingerprint()
            .map_err(|_| StoreError::Unavailable {
                category: "trial signoff readback".into(),
                code: "integrity".into(),
            })?;
        Ok(expected
            .matches(
                &fields.binding.tenant_id,
                &fields.binding.project_id,
                &fingerprint,
            )
            .then_some(SignoffReadback {
                expires_at: fields.expires_at,
                revoked: state.revoked,
                consumed: state.consumed,
            }))
    }
}
