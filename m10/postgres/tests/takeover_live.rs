//! Accounted ownership and uncertain-outcome checks against disposable PostgreSQL.

use std::fmt::Display;
use std::io::{self, Error};
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant};

use postgres::Config;
use writ_broker::grants::ReceiptStatus;
use writ_broker::store::{StoreError, TxStage};
use writ_ledger_postgres::{
    AccountedTakeover, ExecutionReceipt, FenceReceipt, MigrationBinding, MigrationStore,
    PostgresLedger, TakeoverStore,
};

const FIRST: &str = "093fd24a-7c43-404d-884c-067a818e2bb4";
const SECOND: &str = "cfd8fafa-33d1-4c58-b132-1e100059460b";

fn io_error(error: impl Display) -> Error {
    Error::other(error.to_string())
}

fn open(tenant: &str, project: &str) -> io::Result<TakeoverStore> {
    let config = std::env::var("WRIT_M10_TEST_POSTGRES_TAKEOVER_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let ca = std::fs::read(
        std::env::var_os("WRIT_M10_TEST_POSTGRES_CA")
            .ok_or_else(|| Error::other("WRIT_M10_TEST_POSTGRES_CA unset"))?,
    )?;
    let binding = MigrationBinding::new(
        tenant.into(),
        project.into(),
        "a".repeat(64),
        "b".repeat(64),
    )
    .map_err(io_error)?;
    TakeoverStore::connect_tls(&config, &ca, binding).map_err(io_error)
}

#[test]
#[ignore = "requires disposable PostgreSQL TLS integration fixture"]
fn accounts_all_projects_and_replays_exact_results() -> io::Result<()> {
    let mut store = open("enterprise", "active")?;
    let first = AccountedTakeover {
        fence: FenceReceipt {
            predecessor_epoch: 1,
            successor_epoch: 2,
        },
        outstanding: 3,
        quota_limit: 8,
        next_permit: 15002,
    };
    assert_eq!(store.advance(1, FIRST).map_err(io_error)?, Some(first));
    assert!(store.advance(2, SECOND).map_err(io_error)?.is_some());
    assert_eq!(store.advance(1, FIRST).map_err(io_error)?, Some(first));
    assert_eq!(store.advance(3, FIRST).map_err(io_error)?, None);
    let recovered = store
        .discover(Some(3), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| Error::other("missing current fence"))?;
    assert_eq!(recovered.takeover, Some(first));
    assert_eq!(recovered.admission.admitted_epoch, Some(1));
    assert_eq!(store.discover(Some(2), 1, FIRST).map_err(io_error)?, None);
    Ok(())
}

#[test]
#[ignore = "requires disposable PostgreSQL TLS integration fixture"]
fn rejects_unauthorized_project_and_unadmitted_scope() -> io::Result<()> {
    let mut other = open("enterprise", "denied")?;
    assert_eq!(other.advance(1, FIRST).map_err(io_error)?, None);
    assert_eq!(other.discover(None, 1, FIRST).map_err(io_error)?, None);
    let mut unadmitted = open("enterprise", "unadmitted")?;
    let Err(failure) = unadmitted.advance(1, FIRST) else {
        return Err(Error::other("expected pre-admission failure"));
    };
    assert_eq!(failure.stage, TxStage::Body);
    let recovered = unadmitted
        .discover(Some(1), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| Error::other("missing current fence"))?;
    assert_eq!(recovered.admission.admitted_epoch, None);
    assert_eq!(recovered.takeover, None);
    Ok(())
}

#[test]
#[ignore = "requires disposable PostgreSQL TLS integration fixture"]
fn mismatch_and_unknown_commit_leave_no_partial_takeover() -> io::Result<()> {
    for (tenant, project, stage) in [
        ("miscount", "active", TxStage::Body),
        ("enterprise", "failure", TxStage::Commit),
    ] {
        let mut store = open(tenant, project)?;
        let Err(failure) = store.advance(1, FIRST) else {
            return Err(Error::other("expected transaction failure"));
        };
        assert_eq!(failure.stage, stage);
        assert_eq!(failure.outcome_unknown, stage == TxStage::Commit);
        let recovered = open(tenant, project)?
            .discover(Some(1), 1, FIRST)
            .map_err(io_error)?
            .ok_or_else(|| Error::other("rolled-back fence was not retained"))?;
        assert_eq!(recovered.takeover, None);
    }
    Ok(())
}

#[test]
#[ignore = "requires an invalid global permit temporarily staged in another tenant"]
fn refuses_invalid_global_permit() -> io::Result<()> {
    let mut store = open("enterprise", "legacy-guard")?;
    let Err(failure) = store.advance(1, FIRST) else {
        return Err(Error::other("takeover accepted an invalid global permit"));
    };
    assert_eq!(failure.stage, TxStage::Body);
    assert!(!failure.outcome_unknown);
    let recovered = store
        .discover(Some(1), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| Error::other("rolled-back fence was not retained"))?;
    assert_eq!(recovered.takeover, None);
    Ok(())
}

#[test]
#[ignore = "requires disposable PostgreSQL TLS integration fixture"]
fn competing_takeovers_advance_once() -> io::Result<()> {
    let barrier = Arc::new(Barrier::new(2));
    let first = open("enterprise", "race")?;
    let second = open("enterprise", "race")?;
    let handles = [(first, FIRST), (second, SECOND)].map(|(mut store, operation)| {
        let barrier = Arc::clone(&barrier);
        thread::spawn(move || {
            barrier.wait();
            store.advance(1, operation)
        })
    });
    let mut accepted = 0;
    for handle in handles {
        if handle
            .join()
            .map_err(|_| Error::other("worker panic"))?
            .map_err(io_error)?
            .is_some()
        {
            accepted += 1;
        }
    }
    assert_eq!(accepted, 1);
    Ok(())
}

#[test]
#[ignore = "requires a restart after accounts_all_projects_and_replays_exact_results"]
fn accounted_receipt_survives_server_restart() -> io::Result<()> {
    let recovered = open("enterprise", "active")?
        .discover(Some(3), 1, FIRST)
        .map_err(io_error)?
        .and_then(|read| read.takeover)
        .ok_or_else(|| Error::other("missing takeover after restart"))?;
    assert_eq!(recovered.fence.successor_epoch, 2);
    assert_eq!(
        (
            recovered.outstanding,
            recovered.quota_limit,
            recovered.next_permit
        ),
        (3, 8, 15002)
    );
    Ok(())
}

#[test]
#[ignore = "measures durable accounted ownership cycles on disposable PostgreSQL"]
fn live_accounted_takeover_measurement() -> io::Result<()> {
    const CYCLES: usize = 100;
    for (clients, projects) in [(1, 1), (8, 1), (8, 8)] {
        let barrier = Arc::new(Barrier::new(clients + 1));
        let mut handles = Vec::new();
        let stores = (0..clients)
            .map(|worker| open("benchmark", &format!("project-{}", worker % projects)))
            .collect::<io::Result<Vec<_>>>()?;
        for (worker, mut store) in stores.into_iter().enumerate() {
            let ready = Arc::clone(&barrier);
            handles.push(thread::spawn(
                move || -> io::Result<(Vec<Duration>, usize)> {
                    let mut conflicts = 0;
                    let mut samples = Vec::with_capacity(CYCLES);
                    ready.wait();
                    for _ in 0..CYCLES {
                        let started = Instant::now();
                        loop {
                            let epoch = store
                                .discover(None, 1, FIRST)
                                .map_err(io_error)?
                                .ok_or_else(|| Error::other("missing enterprise scope"))?
                                .admission
                                .epoch;
                            let operation = format!("f2026010-{worker:04x}-0000-0000-{epoch:012x}");
                            if let Some(outcome) =
                                store.advance(epoch, &operation).map_err(io_error)?
                            {
                                assert_eq!(outcome.outstanding, 2500);
                                assert_eq!(outcome.next_permit, 15002);
                                samples.push(started.elapsed());
                                break;
                            }
                            conflicts += 1;
                            if started.elapsed() > Duration::from_secs(10) {
                                return Err(Error::other("takeover retry budget exhausted"));
                            }
                        }
                    }
                    Ok((samples, conflicts))
                },
            ));
        }
        let started = Instant::now();
        barrier.wait();
        let mut conflicts = 0;
        let mut samples = Vec::with_capacity(clients * CYCLES);
        for handle in handles {
            let (worker_samples, worker_conflicts) =
                handle.join().map_err(|_| Error::other("worker panic"))??;
            samples.extend(worker_samples);
            conflicts += worker_conflicts;
        }
        let wall = started.elapsed();
        samples.sort_unstable();
        let transactions = samples.len();
        assert_eq!(transactions, clients * CYCLES);
        let p95 = samples[(transactions * 95).div_ceil(100) - 1];
        eprintln!(
            "accounted takeovers: clients={clients}, projects={projects}, committed={transactions}, conflicts={conflicts}, {:.1} cycles/s, p95={:.3} ms",
            transactions as f64 / wall.as_secs_f64(),
            p95.as_secs_f64() * 1000.0,
        );
    }
    Ok(())
}

#[test]
#[ignore = "requires disposable PostgreSQL TLS integration fixture"]
fn discovers_only_the_exact_bound_execution_receipt() -> io::Result<()> {
    let config = std::env::var("WRIT_M10_TEST_POSTGRES_WORKER_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let ca = std::fs::read(
        std::env::var_os("WRIT_M10_TEST_POSTGRES_CA")
            .ok_or_else(|| Error::other("WRIT_M10_TEST_POSTGRES_CA unset"))?,
    )?;
    let binding = MigrationBinding::new(
        "enterprise".into(),
        "other".into(),
        "a".repeat(64),
        "b".repeat(64),
    )
    .map_err(io_error)?;
    let runtime = PostgresLedger::connect_tls(&config, &ca, binding, 1).map_err(io_error)?;
    for (key, fingerprint, expected) in [
        (
            "legacy-unknown",
            "c",
            Some(ExecutionReceipt {
                status: ReceiptStatus::UnknownReconcile,
                permit_number: None,
            }),
        ),
        (
            "observed",
            "d",
            Some(ExecutionReceipt {
                status: ReceiptStatus::ObservedSuccess,
                permit_number: Some(12),
            }),
        ),
        ("dispatched", "b", None),
        ("observed", "f", None),
    ] {
        assert_eq!(
            runtime
                .discover_execution(key, &format!("sha256:{}", fingerprint.repeat(64)))
                .map_err(io_error)?,
            expected
        );
    }
    assert!(open("enterprise", "other")?
        .advance(1, FIRST)
        .map_err(io_error)?
        .is_some());
    let Err(fenced) = runtime.discover_execution("observed", &format!("sha256:{}", "d".repeat(64)))
    else {
        return Err(Error::other(
            "successor did not fence execution receipt discovery",
        ));
    };
    assert_eq!(fenced.error, StoreError::Fenced { mine: 1, stored: 2 });
    Ok(())
}

#[test]
#[ignore = "requires disposable PostgreSQL TLS integration fixture"]
fn legacy_migrator_cannot_advance_an_enterprise_scope_with_a_receipt() -> io::Result<()> {
    let config = std::env::var("WRIT_M10_TEST_POSTGRES_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let ca = std::fs::read(
        std::env::var_os("WRIT_M10_TEST_POSTGRES_CA")
            .ok_or_else(|| Error::other("WRIT_M10_TEST_POSTGRES_CA unset"))?,
    )?;
    let binding = MigrationBinding::new(
        "enterprise".into(),
        "legacy-guard".into(),
        "a".repeat(64),
        "b".repeat(64),
    )
    .map_err(io_error)?;
    let mut legacy = MigrationStore::connect_tls(&config, &ca, binding).map_err(io_error)?;
    let Err(failure) = legacy.advance_fence(1, FIRST) else {
        return Err(Error::other(
            "legacy migration role advanced an enterprise fence",
        ));
    };
    assert_eq!(failure.stage, TxStage::Body);
    assert!(!failure.outcome_unknown);
    let state = legacy
        .discover_fence(Some(1), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| Error::other("original fence is missing"))?;
    assert_eq!(state.receipt, None);
    Ok(())
}
