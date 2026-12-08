//! Trusted in-process lifecycle writer for the configured service. An approved
//! installation supplies the pre-admitted issuer and its signed next head.

use writ_broker::clock::observe;
use writ_broker::store::TxFailure;
use writ_broker::writ_kernel::json::Value;
use writ_ledger_sqlite::delegation::lifecycle::{Row, Transition};
use writ_ledger_sqlite::delegation::{SessionBinding, SessionRef};
use writ_ledger_sqlite::delegation_authority::{Authority, Head, Preparation, PreparedRequest};
use writ_ledger_sqlite::delegation_store::StoreError;
use writ_ledger_sqlite::SqliteLedger;

use crate::seal::{build_request, ConnectionIdentity, SealRefusal, SEAL_LIFETIME_SECONDS};
use crate::Service;

/// Reason the service cannot record a lifecycle event.
#[derive(Debug)]
pub enum SessionWriteError {
    /// The deployment or the selected configured host realm could not be verified.
    Unavailable,
    /// The host proposal did not satisfy the service contract.
    Proposal(SealRefusal),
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

/// A service connection pinned to the generation of its issuer-signed OPEN.
pub struct BoundSession<'a> {
    service: &'a Service,
    connection: &'a ConnectionIdentity,
    authority: &'a Authority<'a>,
    generation: u32,
    agent: String,
}

impl Service {
    /// Bind this admitted connection to an exact signed lifecycle event.
    pub fn bind_session<'a>(
        &'a self,
        connection: &'a ConnectionIdentity,
        authority: &'a Authority<'a>,
        previous: &Head,
        event: Row<'_>,
        seal: &Value,
    ) -> Result<BoundSession<'a>, SessionWriteError> {
        let Transition::Open { binding, .. } = event.transition else {
            return Err(SessionWriteError::Unavailable);
        };
        let host = &connection.binding;
        if self.config().binding(host.uid) != Some(host)
            || connection.os_principal != writ_rpc::os_principal(host.uid)
            || host.tenant_id != authority.scope.tenant
            || host.project_id != authority.scope.project
            || host.adapter_id != authority.realm
            || &host.ingress_key_id != authority.ingress_key
            || binding.scope != authority.scope
            || binding.session.id != connection.session_id
            || binding.principal != host.principal_id
        {
            return Err(SessionWriteError::Unavailable);
        }
        self.record_session_event(authority, previous, event, seal)?;
        Ok(BoundSession {
            service: self,
            connection,
            authority,
            generation: binding.session.generation,
            agent: binding.agent.to_owned(),
        })
    }
}

impl BoundSession<'_> {
    /// Seal the exact host proposal and return the document the independently
    /// admitted issuer must attest. The integration keeps its head fenced.
    pub fn prepare(
        &self,
        proposal: &Value,
        current: &Head,
        head_seal: &Value,
    ) -> Result<PreparedRequest, SessionWriteError> {
        if !self.service.deployment_verified() {
            return Err(SessionWriteError::Unavailable);
        }
        let (base, _) =
            build_request(self.connection, proposal).map_err(SessionWriteError::Proposal)?;
        let mut ledger: &SqliteLedger = self.service.ledger();
        let observed = observe(self.service.clock.as_ref(), &mut ledger)
            .map_err(|_| SessionWriteError::Time)?;
        ledger
            .prepare_session_request(
                self.authority,
                self.service.keys(),
                &observed,
                Preparation {
                    connection: SessionBinding {
                        scope: self.authority.scope,
                        principal: &self.connection.binding.principal_id,
                        agent: &self.agent,
                        session: SessionRef {
                            id: &self.connection.session_id,
                            generation: self.generation,
                        },
                    },
                    current,
                    head_seal,
                    base,
                },
                std::time::Duration::from_secs(SEAL_LIFETIME_SECONDS),
            )
            .map_err(SessionWriteError::Ledger)?
            .map_err(SessionWriteError::Refused)
    }
}
