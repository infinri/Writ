//! Execution on an admitted PostgreSQL worker and its independently fenced sink.

use super::PostgresLedger;
use crate::{unavailable, PostgresEffectAdapter};
use writ_broker::{
    clock::EffectiveClock,
    execute::{Broker, Execution, PermitKeys},
    grants::GrantLabel,
    ingress::{verify_ingress_keyed, IngressBindings},
    keys::{
        AcceptanceKeyRing, AcceptanceRecordKey, KeyId, KeyPurpose, KeySource, KeyStatus,
        KeysUnavailable, Material, RunnerAttestationKey, RunnerKeyRing,
    },
    policy::ActivePolicy,
    refusal::Refusal,
    store::{LedgerStore, StoreError},
    workflow::{
        AcceptanceRecordSource, AttestationSource, EvidenceCatalog, Promotion, SnapshotStore, Trust,
    },
    writ_kernel::json::Value,
};

/// Purpose-separated envelope labels backed by the worker's J-3 key source.
pub struct PostgresPromotionKeys<'a> {
    keys: &'a dyn KeySource,
    clock: &'a (dyn EffectiveClock + Sync),
}

impl<'a> PostgresPromotionKeys<'a> {
    /// Use an independent clock and key source. PostgreSQL checks durable
    /// revocation and registered material in the transaction using these keys.
    pub fn new(keys: &'a dyn KeySource, clock: &'a (dyn EffectiveClock + Sync)) -> Self {
        Self { keys, clock }
    }

    fn lookup<K>(
        &self,
        purpose: KeyPurpose,
        label: &str,
        pick: fn(&Material) -> Option<&K>,
    ) -> Result<KeyStatus<'_, K>, KeysUnavailable> {
        let Some(id) = KeyId::parse(&format!("{}/{label}", purpose.as_str())) else {
            return Ok(KeyStatus::Unknown);
        };
        let now = self.clock.read().map_err(|_| KeysUnavailable)?.effective;
        Ok(match self.keys.key(purpose, &id, now)? {
            KeyStatus::Active(material) => {
                KeyStatus::Active(pick(material).ok_or(KeysUnavailable)?)
            }
            KeyStatus::Unknown => KeyStatus::Unknown,
            KeyStatus::Revoked => KeyStatus::Revoked,
            KeyStatus::Expired => KeyStatus::Expired,
            KeyStatus::NotYetValid => KeyStatus::NotYetValid,
        })
    }
}
impl AcceptanceKeyRing for PostgresPromotionKeys<'_> {
    fn record_key(
        &self,
        label: &str,
    ) -> Result<KeyStatus<'_, AcceptanceRecordKey>, KeysUnavailable> {
        self.lookup(
            KeyPurpose::AcceptanceRecord,
            label,
            Material::acceptance_record,
        )
    }
}
impl RunnerKeyRing for PostgresPromotionKeys<'_> {
    fn runner_key(
        &self,
        label: &str,
    ) -> Result<KeyStatus<'_, RunnerAttestationKey>, KeysUnavailable> {
        self.lookup(
            KeyPurpose::RunnerAttestation,
            label,
            Material::runner_attestation,
        )
    }
}

struct PromotionSources<'a> {
    records: &'a dyn AcceptanceRecordSource,
    attestations: &'a dyn AttestationSource,
    snapshots: &'a dyn SnapshotStore,
}

/// A long-lived controlled-effect worker. The installation supplies the admitted
/// ledger, target, ingress bindings, keys, policy and trusted clock at startup.
/// Callers can submit only sealed actions and optional exact grant labels.
pub struct PostgresWorker<'a, F> {
    broker: Broker<'a, PostgresLedger, PostgresEffectAdapter<F>>,
    ledger: &'a PostgresLedger,
    keys: &'a (dyn KeySource + Sync),
    bindings: &'a IngressBindings,
    clock: &'a (dyn EffectiveClock + Sync),
    active: &'a ActivePolicy,
    sessions: Option<&'a dyn super::delegation::SessionSource>,
    promotion: Option<PromotionSources<'a>>,
}

impl<'a, F> PostgresWorker<'a, F>
where
    F: Fn(&str, &str) -> Result<(), StoreError> + Sync,
{
    /// Bind the worker to a target registered for this migration and epoch.
    pub fn new(
        ledger: &'a PostgresLedger,
        target: &'a PostgresEffectAdapter<F>,
        policy: &'a ActivePolicy,
        clock: &'a (dyn EffectiveClock + Sync),
        keys: &'a (dyn KeySource + Sync),
        bindings: &'a IngressBindings,
    ) -> Result<Self, StoreError> {
        if !target.bound_to(&ledger.binding, ledger.epoch) {
            return Err(unavailable("open", "POSTGRES_WORKER_SINK_BINDING"));
        }
        Ok(Self {
            broker: Broker::with_permit_keys(
                policy,
                clock,
                ledger,
                target,
                PermitKeys::Keyed {
                    source: keys,
                    revocations: ledger,
                },
            ),
            ledger,
            keys,
            bindings,
            clock,
            promotion: None,
            sessions: None,
            active: policy,
        })
    }

    /// Install the owned evidence, immutable snapshot and catalog sources once
    /// in the broker process admitted to commit protected workflow transitions.
    pub fn with_promotion_sources(
        mut self,
        records: &'a dyn AcceptanceRecordSource,
        attestations: &'a dyn AttestationSource,
        snapshots: &'a dyn SnapshotStore,
        catalog: &'a dyn EvidenceCatalog,
        selection: &'a dyn writ_broker::quorum_policy::QuorumPolicyGuard,
    ) -> Self {
        self.broker = self
            .broker
            .with_evidence_catalog(catalog)
            .with_quorum_policy(selection);
        self.promotion = Some(PromotionSources {
            records,
            attestations,
            snapshots,
        });
        self
    }

    /// Install the independent service connection and issuer-head owner.
    pub fn with_session_source(mut self, source: &'a dyn super::delegation::SessionSource) -> Self {
        self.sessions = Some(source);
        self
    }

    /// Create or recover the immutable M4 display for a delegated transition
    /// which the current kernel decision requires a human to approve.
    pub fn request_delegated_approval(
        &self,
        envelope: &Value,
        host_seal: &Value,
        issuer_seal: &Value,
    ) -> Result<writ_broker::approval::ApprovalRequest, Refusal> {
        let current = self
            .sessions
            .ok_or(Refusal::IngressUnauthenticated)?
            .current(envelope)?;
        let proof = super::delegation::SessionPresenter {
            current: &*current,
            envelope,
            host_seal,
            issuer_seal,
            keys: self.keys,
            clock: self.clock,
        };
        let policy = self.active.shared();
        let observed = self.broker.grants().observe()?;
        self.ledger
            .session_approval(&proof, &policy, observed)
            .map_err(|f| Refusal::LedgerUnavailable(f.error))
    }

    /// Submit the host-sealed versioned envelope and the lifecycle issuer's
    /// distinct request attestation. The service supplies the held current head.
    pub fn promote_delegated(
        &self,
        envelope: &Value,
        host_seal: &Value,
        issuer_seal: &Value,
        grant: Option<&GrantLabel>,
    ) -> Result<Promotion, Refusal> {
        let source = self.sessions.ok_or(Refusal::IngressUnauthenticated)?;
        let sources = self
            .promotion
            .as_ref()
            .ok_or(Refusal::AcceptancePolicyUnavailable)?;
        let current = source.current(envelope)?;
        let proof = super::delegation::SessionPresenter {
            current: &*current,
            envelope,
            host_seal,
            issuer_seal,
            keys: self.keys,
            clock: self.clock,
        };
        let keys = PostgresPromotionKeys::new(self.keys, self.clock);
        let trust = Trust {
            records: sources.records,
            attestations: sources.attestations,
            snapshots: sources.snapshots,
            record_keys: &keys,
            runner_keys: &keys,
        };
        Ok(self
            .broker
            .promote_delegated(&trust, &proof, &self.sessions, grant))
    }

    /// Bind one governed source request to its original host and issuer signatures.
    pub fn request_delegated_signoff(
        &self,
        envelope: &Value,
        host_seal: &Value,
        issuer_seal: &Value,
    ) -> Result<Vec<String>, Refusal> {
        let current = self
            .sessions
            .ok_or(Refusal::IngressUnauthenticated)?
            .current(envelope)?;
        let proof = super::delegation::SessionPresenter {
            current: &*current,
            envelope,
            host_seal,
            issuer_seal,
            keys: self.keys,
            clock: self.clock,
        };
        self.with_trust(|trust| self.broker.request_delegated_signoff(trust, &proof))
    }

    /// Submit an ordinary sealed transition to the configured promotion owner.
    pub fn promote(
        &self,
        request: &Value,
        seal: &Value,
        grant: Option<&GrantLabel>,
    ) -> Result<Promotion, Refusal> {
        let verified = self.verify(request, seal)?;
        self.with_trust(|trust| {
            Ok(self
                .broker
                .promote_with_signoff_lineages(trust, &verified, &self.sessions, grant))
        })
    }

    /// Persist requester and agent exclusions from a sealed transition and verified record.
    pub fn request_signoff(&self, request: &Value, seal: &Value) -> Result<Vec<String>, Refusal> {
        let verified = self.verify(request, seal)?;
        self.with_trust(|trust| self.broker.request_signoff(trust, &verified))
    }

    fn with_trust<R>(
        &self,
        operation: impl FnOnce(&Trust<'_>) -> Result<R, Refusal>,
    ) -> Result<R, Refusal> {
        let sources = self
            .promotion
            .as_ref()
            .ok_or(Refusal::AcceptancePolicyUnavailable)?;
        let keys = PostgresPromotionKeys::new(self.keys, self.clock);
        let trust = Trust {
            records: sources.records,
            attestations: sources.attestations,
            snapshots: sources.snapshots,
            record_keys: &keys,
            runner_keys: &keys,
        };
        operation(&trust)
    }

    /// Verify ingress at trusted time and execute under the ledger's workflow
    /// revision. Observe and reconcile uncertain effects under the observer role.
    pub fn execute(
        &self,
        request: &Value,
        seal: &Value,
        grant: Option<&GrantLabel>,
    ) -> Result<Execution, Refusal> {
        let verified = self.verify(request, seal)?;
        Ok(self.broker.execute_from_ledger(&verified, grant))
    }
    fn verify(
        &self,
        request: &Value,
        seal: &Value,
    ) -> Result<writ_broker::ingress::VerifiedRequest, Refusal> {
        self.broker
            .grants()
            .observe()
            .and_then(|now| {
                verify_ingress_keyed(request, Some(seal), self.keys, self.bindings, now.at())
            })
            .inspect_err(|error| {
                let mut ledger = self.ledger;
                let _ = ledger.record_refusal(error.code());
            })
    }
}
