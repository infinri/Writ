//! Execution on an admitted PostgreSQL worker and its independently fenced sink.

use super::PostgresLedger;
use crate::{unavailable, PostgresEffectAdapter};
use writ_broker::{
    clock::EffectiveClock,
    execute::{Broker, Execution, PermitKeys},
    grants::GrantLabel,
    ingress::{verify_ingress_keyed, IngressBindings},
    keys::KeySource,
    policy::ActivePolicy,
    refusal::Refusal,
    store::{LedgerStore, StoreError},
    writ_kernel::json::Value,
};

/// A long-lived controlled-effect worker. The installation supplies the admitted
/// ledger, target, ingress bindings, keys, policy and trusted clock at startup.
/// Callers can submit only sealed actions and optional exact grant labels.
pub struct PostgresWorker<'a, F> {
    broker: Broker<'a, PostgresLedger, PostgresEffectAdapter<F>>,
    ledger: &'a PostgresLedger,
    keys: &'a (dyn KeySource + Sync),
    bindings: &'a IngressBindings,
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
        })
    }

    /// Verify ingress at trusted time and execute under the ledger's workflow
    /// revision. Observe and reconcile uncertain effects under the observer role.
    pub fn execute(
        &self,
        request: &Value,
        seal: &Value,
        grant: Option<&GrantLabel>,
    ) -> Result<Execution, Refusal> {
        let verified = self
            .broker
            .grants()
            .observe()
            .and_then(|now| {
                verify_ingress_keyed(request, Some(seal), self.keys, self.bindings, now.at())
            })
            .inspect_err(|error| {
                let mut ledger = self.ledger;
                let _ = ledger.record_refusal(error.code());
            })?;
        Ok(self.broker.execute_from_ledger(&verified, grant))
    }
}
