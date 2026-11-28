//! Trusted in-process runner composition (M5a-07a, D-049).
//!
//! The caller is the service's broker composition. This module adds no ingress.
//! Applications still pass through the broker's existing permit and effect
//! lifecycle. The runner store commits its consuming start before invoking the
//! launcher, and a lost outcome remains uncertain.

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use writ_broker::effects::EffectAdapter;
use writ_broker::execute::{Broker, PermitKeys};
use writ_broker::policy::ActivePolicy;
use writ_broker::runner::{
    LedgerClock, Limits, RunnerAdapter, RunnerConfig, RunnerRequirements, RunnerSources,
};
use writ_containment::client::{ClientConfig, LauncherSandbox, Readiness};
use writ_ledger_sqlite::{SqliteLedger, SqliteRunnerStore};

use crate::runner_inputs::{OperatorCommands, RunnerKeys};
use crate::{Lifecycle, Running, Service, StartError};

struct LauncherReadiness<'a>(&'a Service);

#[derive(Default)]
pub(super) struct LauncherBrokerState {
    owner: Mutex<()>,
    reconciled: AtomicBool,
}

struct Reconciled<'a>(&'a AtomicBool);

impl LauncherBrokerState {
    pub(super) fn available(&self, service: &Service) -> bool {
        self.reconciled.load(Ordering::Acquire)
            && LauncherReadiness(service).verified()
            && self.reconciled.load(Ordering::Acquire)
    }

    fn begin(&self) -> Result<MutexGuard<'_, ()>, StartError> {
        self.owner.try_lock().map_err(|_| StartError::RunnerOwned)
    }

    fn mark_reconciled(&self) -> Reconciled<'_> {
        self.reconciled.store(true, Ordering::Release);
        Reconciled(&self.reconciled)
    }
}

impl Drop for Reconciled<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

/// Trusted inputs for the service's launcher-backed broker.
pub struct LauncherBrokerConfig<'a> {
    /// An existing runner store opened against this service's ledger.
    pub runner_store: &'a Path,
    /// Root-owned launcher settings and pins.
    pub client: ClientConfig,
    /// Runner wall-time and output limits.
    pub limits: Limits,
    /// Lifetime of a recorded attestation.
    pub freshness: Duration,
    /// The sole active coordination gate for this ledger.
    pub policy: &'a ActivePolicy,
    /// Existing controlled effect route.
    pub primary: &'a dyn EffectAdapter,
    /// Existing filesystem effect routes, including unavailable roots.
    pub fs_roots: &'a [(&'a str, &'a dyn EffectAdapter)],
}

pub(super) type LauncherBroker<'a> = Broker<'a, SqliteLedger, dyn EffectAdapter + 'a>;

impl Readiness for LauncherReadiness<'_> {
    fn verified(&self) -> bool {
        !self.0.launcher_withdrawn.load(Ordering::Acquire)
            && self
                .0
                .sweep
                .as_ref()
                .is_some_and(|report| report.containment_ready())
            && self.0.deployment_verified()
            && !self.0.launcher_withdrawn.load(Ordering::Acquire)
    }

    fn withdraw(&self, reason: &str) {
        if !self.0.launcher_withdrawn.swap(true, Ordering::AcqRel) {
            eprintln!("writ-serviced: launcher readiness withdrawn: {reason}");
        }
    }
}

impl Running {
    /// Whether this service has an active, reconciled launcher broker and is
    /// accepting work with a current deployment proof. Launcher connections
    /// still authenticate the peer and verify the pins on every execution.
    pub fn launcher_broker_reconciled(&self) -> bool {
        self.launcher_broker.available(&self.service) && !self.lifecycle.is_stopping()
    }

    /// Compose the existing governed runner with the launcher over this
    /// service's ledger and snapshot store. All inputs are trusted in-process
    /// configuration. Hold the callback for the lifetime of the production
    /// dispatch loop so every request shares the broker's locks and routes.
    pub fn with_launcher_broker<R>(
        &self,
        inputs: LauncherBrokerConfig<'_>,
        serve: impl FnOnce(&LauncherBroker<'_>) -> R,
    ) -> Result<R, StartError> {
        with_broker(
            &self.service,
            &self.launcher_broker,
            &self.lifecycle,
            self.job_termination(),
            inputs,
            serve,
        )
    }
}

pub(super) fn with_broker<R>(
    service: &Service,
    state: &LauncherBrokerState,
    lifecycle: &Lifecycle,
    jobs: &Arc<AtomicBool>,
    inputs: LauncherBrokerConfig<'_>,
    serve: impl FnOnce(&LauncherBroker<'_>) -> R,
) -> Result<R, StartError> {
    let _owner = state.begin()?;
    let config = service
        .config
        .sweep
        .as_ref()
        .ok_or(StartError::RunnerReadiness)?;
    if !inputs.runner_store.is_absolute()
        || inputs.client.run_root != config.run_root
        || inputs.client.socket != Path::new("/run/writ-launcher/launch.sock")
        || inputs.client.launcher_uid != 0
    {
        return Err(StartError::RunnerReadiness);
    }
    let readiness = LauncherReadiness(service);
    if lifecycle.is_stopping() || !readiness.verified() {
        return Err(StartError::RunnerReadiness);
    }
    let store = SqliteRunnerStore::open(inputs.runner_store, service.ledger.ledger_id())
        .map_err(StartError::RunnerStore)?;
    let commands = OperatorCommands::load().ok_or(StartError::RunnerReadiness)?;
    let keys = RunnerKeys(service);
    let work_root = inputs.client.run_root.clone();
    let sandbox =
        LauncherSandbox::new(inputs.client, &readiness).with_termination(Arc::clone(jobs));
    let clock = LedgerClock::new(service.clock.as_ref(), service.ledger.as_ref());
    let adapter = RunnerAdapter::new(
        &store,
        RunnerSources {
            state: service.ledger.as_ref(),
            commands: &commands,
            snapshots: service.snapshots.as_ref(),
            keys: &keys,
            sandbox: &sandbox,
            clock: &clock,
        },
        RunnerConfig {
            requirements: RunnerRequirements::production(),
            limits: inputs.limits,
            freshness: inputs.freshness,
            work_root,
        },
    );
    let mut broker = Broker::with_permit_keys(
        inputs.policy,
        service.clock.as_ref(),
        service.ledger.as_ref(),
        inputs.primary,
        PermitKeys::Keyed {
            source: &service.keys,
            revocations: service.ledger.as_ref(),
        },
    )
    .with_runner(&adapter);
    for (id, effect) in inputs.fs_roots {
        broker = broker.with_fs_root(id, *effect);
    }
    broker.reconcile().map_err(StartError::RunnerReconcile)?;
    if lifecycle.is_stopping() || !readiness.verified() {
        return Err(StartError::RunnerReadiness);
    }
    let _reconciled = state.mark_reconciled();
    Ok(serve(&broker))
}

#[cfg(test)]
#[allow(clippy::expect_used)]
mod tests {
    use super::*;

    #[test]
    fn composition_is_exclusive_and_reconciled_only_for_its_callback() {
        let state = LauncherBrokerState::default();
        let first = state.begin().expect("first composition");
        assert!(!state.reconciled.load(Ordering::Acquire));
        assert!(matches!(state.begin(), Err(StartError::RunnerOwned)));
        let reconciled = state.mark_reconciled();
        assert!(state.reconciled.load(Ordering::Acquire));
        assert!(matches!(state.begin(), Err(StartError::RunnerOwned)));
        drop(reconciled);
        assert!(!state.reconciled.load(Ordering::Acquire));
        assert!(matches!(state.begin(), Err(StartError::RunnerOwned)));
        drop(first);

        let refused = state.begin().expect("subsequent composition");
        drop(refused);
        assert!(!state.reconciled.load(Ordering::Acquire));
        assert!(state.begin().is_ok());
    }
}
