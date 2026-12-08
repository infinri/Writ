//! Trusted in-process lifecycle writer for the configured service. An approved
//! installation supplies the pre-admitted issuer and its signed next head.

use writ_broker::approval_store::{
    CeremonyBegin, CeremonyFinish, CeremonyOp, CeremonyOutcome, IssuedChallenge,
};
use writ_broker::clock::{observe, ObservedTime};
use writ_broker::human::SubjectId;
use writ_broker::refusal::Refusal;
use writ_broker::store::TxFailure;
use writ_broker::writ_kernel::json::Value;
use writ_ledger_sqlite::delegation::lifecycle::{Row, Transition};
use writ_ledger_sqlite::delegation::{SessionBinding, SessionRef};
use writ_ledger_sqlite::delegation_authority::{
    Authority, CeremonyProof, Evidence, Head, Preparation, PreparedRequest,
};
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
    /// The normal human approval channel refused the ceremony.
    Ceremony(Refusal),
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
    fn binding(&self) -> SessionBinding<'_> {
        SessionBinding {
            scope: self.authority.scope,
            principal: &self.connection.binding.principal_id,
            agent: &self.agent,
            session: SessionRef {
                id: &self.connection.session_id,
                generation: self.generation,
            },
        }
    }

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
                    connection: self.binding(),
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

/// Signed response for a prepared action presented under its fresh issuer fence.
pub struct AttestedAction<'a> {
    /// Producer's full versioned envelope.
    pub envelope: &'a Value,
    /// Authenticated host seal over that exact envelope.
    pub ingress_seal: &'a Value,
    /// Independently held current issuer head.
    pub current: &'a Head,
    /// Issuer's current-head signature.
    pub head_seal: &'a Value,
    /// Issuer's signature over the producer's request attestation.
    pub request_seal: &'a Value,
}

impl BoundSession<'_> {
    fn with_attestation<T>(
        &self,
        attested: AttestedAction<'_>,
        apply: impl FnOnce(
            &SqliteLedger,
            ObservedTime,
            &CeremonyProof<'_>,
        ) -> Result<T, SessionWriteError>,
    ) -> Result<T, SessionWriteError> {
        if !self.service.deployment_verified() {
            return Err(SessionWriteError::Unavailable);
        }
        let raw = attested
            .envelope
            .get("action_request")
            .ok_or(SessionWriteError::Unavailable)?;
        if &self
            .authority
            .ingress_document(raw, self.binding())
            .map_err(SessionWriteError::Refused)?
            != attested.envelope
        {
            return Err(SessionWriteError::Unavailable);
        }
        let evidence = Evidence {
            connection: self.binding(),
            request: raw,
            current: attested.current,
            head_seal: attested.head_seal,
            request_seal: attested.request_seal,
            ingress_seal: attested.ingress_seal,
        };
        let mut ledger: &SqliteLedger = self.service.ledger();
        let now = observe(self.service.clock.as_ref(), &mut ledger)
            .map_err(|_| SessionWriteError::Time)?;
        let proof = CeremonyProof {
            authority: self.authority,
            keys: self.service.keys(),
            evidence: &evidence,
        };
        apply(ledger, now, &proof)
    }

    /// Begin a challenge using the service's configured human verifier. The
    /// submitted subject selects eligible credentials; only its actual
    /// authenticator can complete the resulting challenge.
    pub fn begin_approval(
        &self,
        attested: AttestedAction<'_>,
        request_id: &str,
        subject: &SubjectId,
        idempotency_key: &str,
    ) -> Result<IssuedChallenge, SessionWriteError> {
        self.with_attestation(attested, |ledger, now, proof| {
            let op = CeremonyOp::Approve {
                request_id: request_id.to_owned(),
            };
            ledger
                .begin_delegated_approval(
                    &CeremonyBegin {
                        op: &op,
                        subject,
                        idempotency_key,
                        now,
                    },
                    proof,
                )
                .map_err(SessionWriteError::Ledger)?
                .map_err(SessionWriteError::Ceremony)
        })
    }

    /// Verify the human assertion and the live issuer proof inside the
    /// committing approval transaction. No installed page registers this path.
    pub fn finish_approval(
        &self,
        attested: AttestedAction<'_>,
        request_id: &str,
        challenge_id: &str,
        response: &[u8],
        idempotency_key: &str,
    ) -> Result<CeremonyOutcome, SessionWriteError> {
        self.with_attestation(attested, |ledger, now, proof| {
            let op = CeremonyOp::Approve {
                request_id: request_id.to_owned(),
            };
            ledger
                .finish_delegated_approval(
                    &CeremonyFinish {
                        op: &op,
                        challenge_id,
                        response,
                        idempotency_key,
                        now,
                    },
                    proof,
                )
                .map_err(SessionWriteError::Ledger)?
                .map_err(SessionWriteError::Ceremony)
        })
    }
}

impl crate::Running {
    /// Serve trusted delegated approval intake under the reconciled broker's
    /// actual policy and ledger. No installed listener registers this callback.
    pub fn with_delegated_approval_intake<R>(
        &self,
        inputs: crate::LauncherBrokerConfig<'_>,
        serve: impl FnOnce(
            &dyn Fn(&BoundSession<'_>, AttestedAction<'_>) -> Result<String, SessionWriteError>,
        ) -> R,
    ) -> Result<R, crate::StartError> {
        let policy = inputs.policy;
        self.with_launcher_broker(inputs, |_| {
            serve(&|session, attested| {
                let _in_flight = self
                    .lifecycle()
                    .enter()
                    .ok_or(SessionWriteError::Unavailable)?;
                if !std::ptr::eq(session.service, self.service().as_ref())
                    || !self.launcher_broker_reconciled()
                {
                    return Err(SessionWriteError::Unavailable);
                }
                let hold = policy.shared();
                session.with_attestation(attested, |ledger, observed, proof| {
                    ledger
                        .record_delegated_approval(
                            proof.authority,
                            proof.keys,
                            observed,
                            &hold,
                            proof.evidence,
                        )
                        .map_err(SessionWriteError::Ledger)?
                        .map_err(SessionWriteError::Refused)
                })
            })
        })
    }
}

impl crate::Running {
    /// Dispatch an approved, signed action through the existing reconciled
    /// broker and effect routes. The grant label derives from the stored
    /// approval ID; the ledger rechecks that request under both transactions.
    pub fn with_delegated_grant_dispatch<R>(
        &self,
        inputs: crate::LauncherBrokerConfig<'_>,
        serve: impl FnOnce(
            &dyn Fn(
                &BoundSession<'_>,
                AttestedAction<'_>,
                &str,
            ) -> Result<writ_broker::execute::Execution, SessionWriteError>,
        ) -> R,
    ) -> Result<R, crate::StartError> {
        self.with_launcher_broker(inputs, |broker| {
            serve(&|session, attested, approval| {
                let _in_flight = self
                    .lifecycle()
                    .enter()
                    .ok_or(SessionWriteError::Unavailable)?;
                if !std::ptr::eq(session.service, self.service().as_ref())
                    || !self.launcher_broker_reconciled()
                {
                    return Err(SessionWriteError::Unavailable);
                }
                let label = writ_broker::grants::approval_grant_label(approval)
                    .ok_or(SessionWriteError::Unavailable)?;
                session.with_attestation(attested, |_, _, proof| {
                    Ok(broker.execute_delegated(proof, &label))
                })
            })
        })
    }
}
