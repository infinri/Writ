//! Scoped result readback for the stopped service ledger in owner-operated trials.

use std::path::Path;

use writ_broker::approval::ApprovalStatus;
use writ_broker::approval_store::ApprovalLedger;
use writ_broker::store::StoreError;
use writ_broker::writ_kernel::{
    ids,
    json::{self, Digest, Value},
    time::Timestamp,
};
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

#[derive(Clone, Copy)]
struct RecordBinding<'a> {
    tenant: &'a str,
    project: &'a str,
    id: &'a str,
    fingerprint: &'a str,
}

impl<'a> From<ExpectedRecord<'a>> for RecordBinding<'a> {
    fn from(expected: ExpectedRecord<'a>) -> Self {
        Self {
            tenant: expected.tenant,
            project: expected.project,
            id: expected.id,
            fingerprint: expected.fingerprint.as_str(),
        }
    }
}

impl RecordBinding<'_> {
    fn valid(&self) -> bool {
        [self.tenant, self.project, self.id]
            .into_iter()
            .all(ids::is_id)
            && ids::is_digest(self.fingerprint)
    }

    fn matches(&self, tenant: &str, project: &str, fingerprint: &Digest) -> bool {
        self.tenant == tenant && self.project == project && self.fingerprint == fingerprint.as_str()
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
        self.approval_bound(expected.into())
    }

    fn approval_bound(
        &self,
        expected: RecordBinding<'_>,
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
        self.signoff_bound(expected.into())
    }

    fn signoff_bound(
        &self,
        expected: RecordBinding<'_>,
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

/// Commands accept one small operator-prepared document on standard input.
pub const MAX_REQUEST_BYTES: usize = 4096;

/// Failure to inspect the stopped trial ledger.
#[derive(Debug)]
pub enum InspectError {
    /// The operator input did not match the closed readback contract.
    Request,
    /// Ledger ownership or readback failed.
    Store(StoreError),
}

enum Kind {
    Approval,
    Signoff,
}

fn parse_request(value: &Value) -> Option<(Kind, RecordBinding<'_>)> {
    let fields = value.as_obj()?;
    let text = |key: &str| fields.get(key).and_then(Value::as_str);
    if fields.len() != 6 || text("contract")? != "writ-trial-readback/1" {
        return None;
    }
    let kind = match text("kind")? {
        "approval" => Kind::Approval,
        "signoff" => Kind::Signoff,
        _ => return None,
    };
    let binding = RecordBinding {
        tenant: text("tenant")?,
        project: text("project")?,
        id: text("id")?,
        fingerprint: text("fingerprint")?,
    };
    binding.valid().then_some((kind, binding))
}

/// Read one scoped result from the configured stopped ledger. Validate
/// the request before acquiring ownership and bind the result to the
/// digest of the exact input document.
pub fn inspect(ledger: &Path, request: &[u8]) -> Result<Value, InspectError> {
    if request.len() > MAX_REQUEST_BYTES {
        return Err(InspectError::Request);
    }
    let document = json::parse(request).map_err(|_| InspectError::Request)?;
    let (kind, binding) = parse_request(&document).ok_or(InspectError::Request)?;
    let readback = TrialReadback::open(ledger).map_err(InspectError::Store)?;
    let outcome = match kind {
        Kind::Approval => readback
            .approval_bound(binding)
            .map_err(InspectError::Store)?
            .map_or(Value::Null, |status| json::s(status.as_str())),
        Kind::Signoff => readback
            .signoff_bound(binding)
            .map_err(InspectError::Store)?
            .map_or(Value::Null, |status| {
                json::obj([
                    ("expires_at", json::s(&status.expires_at.to_string())),
                    ("revoked", Value::Bool(status.revoked)),
                    ("consumed", Value::Bool(status.consumed)),
                ])
            }),
    };
    Ok(json::obj([
        ("contract", json::s("writ-trial-readback-result/1")),
        (
            "request_digest",
            json::s(Digest::of_bytes(request).as_str()),
        ),
        ("outcome", outcome),
    ]))
}
