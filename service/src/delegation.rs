//! Trusted in-process lifecycle writer for the configured service. An approved
//! installation supplies the pre-admitted issuer and its signed next head.

use writ_broker::clock::observe;
use writ_broker::store::TxFailure;
use writ_broker::writ_kernel::json::Value;
use writ_ledger_sqlite::delegation::lifecycle::Row;
use writ_ledger_sqlite::delegation_authority::{Authority, Head};
use writ_ledger_sqlite::delegation_store::StoreError;
use writ_ledger_sqlite::SqliteLedger;

use crate::Service;

/// Reason the service cannot record a lifecycle event.
#[derive(Debug)]
pub enum SessionWriteError {
    /// The deployment or the selected configured host realm could not be verified.
    Unavailable,
    /// The service could not persist trusted time.
    Time,
    /// The issuer, history, scope or next event was refused.
    Refused(StoreError),
    /// Ledger transaction failure, including the original commit uncertainty.
    Ledger(TxFailure),
}

impl Service {
    /// Verify a pre-admitted issuer's next event and update the owner-fenced
    /// ledger. This entry point has no socket registration. A separate host
    /// deployment owns issuer provisioning and the protected transport.
    pub fn record_session_event(
        &self,
        authority: &Authority<'_>,
        previous: &Head,
        event: Row<'_>,
        seal: &Value,
    ) -> Result<Head, SessionWriteError> {
        if !self.deployment_verified()
            || self.ledger().ledger_id().as_str() != authority.ledger
            || !self.config().host_bindings.iter().any(|binding| {
                binding.tenant_id == authority.scope.tenant
                    && binding.project_id == authority.scope.project
                    && binding.adapter_id == authority.realm
                    && &binding.ingress_key_id == authority.ingress_key
            })
        {
            return Err(SessionWriteError::Unavailable);
        }
        let mut ledger: &SqliteLedger = self.ledger();
        let observed =
            observe(self.clock.as_ref(), &mut ledger).map_err(|_| SessionWriteError::Time)?;
        self.ledger()
            .record_session_event(authority, self.keys(), &observed, previous, event, seal)
            .map_err(SessionWriteError::Ledger)?
            .map_err(SessionWriteError::Refused)
    }
}
