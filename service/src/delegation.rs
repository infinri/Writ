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
#[derive(Clone, Copy)]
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
    fn evidence<'a>(
        &'a self,
        attested: AttestedAction<'a>,
    ) -> Result<Evidence<'a>, SessionWriteError> {
        if !self.service.deployment_verified() {
            return Err(SessionWriteError::Unavailable);
        }
        let raw = attested
            .envelope
            .get("action_request")
            .ok_or(SessionWriteError::Unavailable)?;
        let members = attested
            .envelope
            .get("members")
            .ok_or(SessionWriteError::Unavailable)?;
        if &self
            .authority
            .ingress_document(raw, self.binding(), members)
            .map_err(SessionWriteError::Refused)?
            != attested.envelope
        {
            return Err(SessionWriteError::Unavailable);
        }
        Ok(Evidence {
            connection: self.binding(),
            request: raw,
            members,
            current: attested.current,
            head_seal: attested.head_seal,
            request_seal: attested.request_seal,
            ingress_seal: attested.ingress_seal,
        })
    }

    fn with_attestation<T>(
        &self,
        attested: AttestedAction<'_>,
        apply: impl FnOnce(
            &SqliteLedger,
            ObservedTime,
            &CeremonyProof<'_>,
        ) -> Result<T, SessionWriteError>,
    ) -> Result<T, SessionWriteError> {
        let evidence = self.evidence(attested)?;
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

/// One independently signed source request on its original service connection.
pub struct SignoffSource<'a> {
    /// Connection bound to the signed OPEN event.
    pub session: &'a BoundSession<'a>,
    /// Current issuer head, host envelope and request attestation.
    pub action: AttestedAction<'a>,
}

/// Every governed source for one signoff named by the verified acceptance record.
pub struct SignoffSources<'a> {
    /// The record's named signoff.
    pub id: &'a str,
    /// Source requests retained under current issuer fences.
    pub requests: &'a [SignoffSource<'a>],
}

/// Installation-selected record and runner evidence stores. The service supplies
/// the immutable snapshot store, verified key source and trusted observation time.
pub struct WorkflowSources<'a> {
    /// Reviewed acceptance records.
    pub records: &'a dyn writ_broker::workflow::AcceptanceRecordSource,
    /// Reviewed runner attestations.
    pub attestations: &'a dyn writ_broker::workflow::AttestationSource,
}

impl WorkflowSources<'_> {
    fn trust<'a>(
        &'a self,
        service: &'a Service,
        keys: &'a writ_broker::keys::SourceRing<'_>,
    ) -> writ_broker::workflow::Trust<'a> {
        writ_broker::workflow::Trust {
            records: self.records,
            attestations: self.attestations,
            record_keys: keys,
            runner_keys: keys,
            snapshots: service.snapshots().as_ref(),
        }
    }
}

/// Delegated operations sharing one reconciled broker, its locks and its active policy.
pub struct DelegatedBroker<'a, 'owner> {
    running: &'a crate::Running,
    broker: &'a crate::launcher_runner::LauncherBroker<'owner>,
    policy: &'a writ_broker::policy::ActivePolicy,
}

impl DelegatedBroker<'_, '_> {
    fn enter(&self) -> Result<crate::InFlight, SessionWriteError> {
        let active = self
            .running
            .lifecycle()
            .enter()
            .ok_or(SessionWriteError::Unavailable)?;
        if !self.running.launcher_broker_reconciled() {
            return Err(SessionWriteError::Unavailable);
        }
        Ok(active)
    }

    fn require_connection(&self, session: &BoundSession<'_>) -> Result<(), SessionWriteError> {
        if std::ptr::eq(session.service, self.running.service().as_ref()) {
            Ok(())
        } else {
            Err(SessionWriteError::Unavailable)
        }
    }

    /// Freeze a require-approval decision under this broker's policy and current revision.
    pub fn record_approval(
        &self,
        session: &BoundSession<'_>,
        attested: AttestedAction<'_>,
    ) -> Result<String, SessionWriteError> {
        let _active = self.enter()?;
        self.require_connection(session)?;
        let hold = self.policy.shared();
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
    }

    /// Route the exact approved grant through the configured effect adapter.
    pub fn execute(
        &self,
        session: &BoundSession<'_>,
        attested: AttestedAction<'_>,
        approval: &str,
    ) -> Result<writ_broker::execute::Execution, SessionWriteError> {
        let _active = self.enter()?;
        self.require_connection(session)?;
        let label = writ_broker::grants::approval_grant_label(approval)
            .ok_or(SessionWriteError::Unavailable)?;
        session.with_attestation(attested, |_, _, proof| {
            Ok(self.broker.execute_delegated(proof, &label))
        })
    }

    /// Register named human signoff contexts against the service-authenticated acceptance record.
    pub fn request_signoff(
        &self,
        session: &BoundSession<'_>,
        attested: AttestedAction<'_>,
        sources: &WorkflowSources<'_>,
    ) -> Result<Vec<String>, SessionWriteError> {
        let _active = self.enter()?;
        self.require_connection(session)?;
        session.with_attestation(attested, |_, now, proof| {
            let service = self.running.service();
            let keys = writ_broker::keys::SourceRing::new(service.keys(), now.at());
            self.broker
                .request_delegated_signoff(&sources.trust(service, &keys), proof)
                .map_err(SessionWriteError::Ceremony)
        })
    }

    fn with_signoff_sources<T>(
        &self,
        groups: &[SignoffSources<'_>],
        apply: impl FnOnce(
            &[writ_ledger_sqlite::delegation_authority::SignoffProofs<'_>],
        ) -> Result<T, SessionWriteError>,
    ) -> Result<T, SessionWriteError> {
        let mut evidence = Vec::new();
        for group in groups {
            let mut requests = Vec::new();
            for source in group.requests {
                self.require_connection(source.session)?;
                requests.push((
                    source.session.authority,
                    source.session.evidence(source.action)?,
                ));
            }
            evidence.push(requests);
        }
        let keys = self.running.service().keys();
        let proofs: Vec<Vec<_>> = evidence
            .iter()
            .map(|requests| {
                requests
                    .iter()
                    .map(|(authority, evidence)| CeremonyProof {
                        authority,
                        keys,
                        evidence,
                    })
                    .collect()
            })
            .collect();
        let named: Vec<_> = groups
            .iter()
            .zip(&proofs)
            .map(
                |(group, sources)| writ_ledger_sqlite::delegation_authority::SignoffProofs {
                    signoff_id: group.id,
                    sources,
                },
            )
            .collect();
        apply(&named)
    }

    /// Issue a challenge and return exactly the display fingerprinted by that challenge.
    pub fn begin_signoff(
        &self,
        group: SignoffSources<'_>,
        op: &CeremonyOp,
        subject: &SubjectId,
        idempotency_key: &str,
    ) -> Result<(IssuedChallenge, Value), SessionWriteError> {
        let _active = self.enter()?;
        let service = self.running.service();
        let mut ledger: &SqliteLedger = service.ledger();
        let now =
            observe(service.clock.as_ref(), &mut ledger).map_err(|_| SessionWriteError::Time)?;
        self.with_signoff_sources(&[group], |groups| {
            let [proofs] = groups else {
                return Err(SessionWriteError::Unavailable);
            };
            ledger
                .begin_delegated_signoff(
                    &CeremonyBegin {
                        op,
                        subject,
                        idempotency_key,
                        now,
                    },
                    proofs,
                )
                .map_err(SessionWriteError::Ledger)?
                .map_err(SessionWriteError::Ceremony)
        })
    }

    /// Verify the human assertion with this ledger's approved channel and a fresh source set.
    pub fn finish_signoff(
        &self,
        group: SignoffSources<'_>,
        op: &CeremonyOp,
        challenge_id: &str,
        response: &[u8],
        idempotency_key: &str,
    ) -> Result<CeremonyOutcome, SessionWriteError> {
        let _active = self.enter()?;
        let service = self.running.service();
        let mut ledger: &SqliteLedger = service.ledger();
        let now =
            observe(service.clock.as_ref(), &mut ledger).map_err(|_| SessionWriteError::Time)?;
        self.with_signoff_sources(&[group], |groups| {
            let [proofs] = groups else {
                return Err(SessionWriteError::Unavailable);
            };
            ledger
                .finish_delegated_signoff(
                    &CeremonyFinish {
                        op,
                        challenge_id,
                        response,
                        idempotency_key,
                        now,
                    },
                    proofs,
                )
                .map_err(SessionWriteError::Ledger)?
                .map_err(SessionWriteError::Ceremony)
        })
    }

    /// Promote a governed signoff with a separately admitted J-2 peer and the
    /// service's J-6 seal. A presenter from the lifecycle realm needs its own proof.
    pub fn promote_with_signoff_sources(
        &self,
        connection: &ConnectionIdentity,
        proposal: &Value,
        groups: &[SignoffSources<'_>],
        sources: &WorkflowSources<'_>,
        approval: Option<&str>,
    ) -> Result<writ_broker::workflow::Promotion, SessionWriteError> {
        let _active = self.enter()?;
        let service = self.running.service();
        let binding = &connection.binding;
        if service.config().binding(binding.uid) != Some(binding)
            || connection.os_principal != writ_rpc::os_principal(binding.uid)
            || groups.is_empty()
        {
            return Err(SessionWriteError::Unavailable);
        }
        let label = Self::grant_label(approval)?;
        let now = service.now().ok_or(SessionWriteError::Time)?;
        let sealed = crate::seal::seal(
            connection,
            proposal,
            service.keys(),
            service.ledger().as_ref(),
            now,
        )
        .map_err(SessionWriteError::Proposal)?;
        let keys = writ_broker::keys::SourceRing::new(service.keys(), now);
        self.with_signoff_sources(groups, |groups| {
            Ok(self.broker.promote_with_signoff_lineages(
                &sources.trust(service, &keys),
                &sealed.verified,
                groups,
                label.as_ref(),
            ))
        })
    }

    fn grant_label(
        approval: Option<&str>,
    ) -> Result<Option<writ_broker::grants::GrantLabel>, SessionWriteError> {
        approval
            .map(|id| {
                writ_broker::grants::approval_grant_label(id).ok_or(SessionWriteError::Unavailable)
            })
            .transpose()
    }

    /// Promote with the service's key source and immutable snapshots; signoff
    /// consumption and the workflow compare-and-set share the owner transaction.
    pub fn promote(
        &self,
        presenter: SignoffSource<'_>,
        groups: &[SignoffSources<'_>],
        sources: &WorkflowSources<'_>,
        approval: Option<&str>,
    ) -> Result<writ_broker::workflow::Promotion, SessionWriteError> {
        let _active = self.enter()?;
        self.require_connection(presenter.session)?;
        let label = Self::grant_label(approval)?;
        self.with_signoff_sources(groups, |groups| {
            presenter
                .session
                .with_attestation(presenter.action, |_, now, proof| {
                    let service = self.running.service();
                    let keys = writ_broker::keys::SourceRing::new(service.keys(), now.at());
                    Ok(self.broker.promote_delegated(
                        &sources.trust(service, &keys),
                        proof,
                        groups,
                        label.as_ref(),
                    ))
                })
        })
    }
}

impl crate::Running {
    /// Compose all delegated operations for a single trusted in-process integration.
    /// Socket and page registration remain subject to the installed M5 gates.
    pub fn with_delegated_broker<R>(
        &self,
        inputs: crate::LauncherBrokerConfig<'_>,
        serve: impl FnOnce(&DelegatedBroker<'_, '_>) -> R,
    ) -> Result<R, crate::StartError> {
        let policy = inputs.policy;
        self.with_launcher_broker(inputs, |broker| {
            serve(&DelegatedBroker {
                running: self,
                broker,
                policy,
            })
        })
    }

    /// Run a trusted approval intake using the same reconciled broker composition.
    pub fn with_delegated_approval_intake<R>(
        &self,
        inputs: crate::LauncherBrokerConfig<'_>,
        serve: impl FnOnce(
            &dyn Fn(&BoundSession<'_>, AttestedAction<'_>) -> Result<String, SessionWriteError>,
        ) -> R,
    ) -> Result<R, crate::StartError> {
        self.with_delegated_broker(inputs, |broker| {
            serve(&|session, action| broker.record_approval(session, action))
        })
    }

    /// Run a trusted approved grant dispatch using the same reconciled broker composition.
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
        self.with_delegated_broker(inputs, |broker| {
            serve(&|session, action, id| broker.execute(session, action, id))
        })
    }
}
