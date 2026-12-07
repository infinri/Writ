//! Conventional PostgreSQL TLS tests for a fresh disposable database.

use std::fmt::Display;
use std::io;
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant};

use postgres::Config;
use writ_broker::approval::{ApprovalRequest, ApprovalStatus, NewApprovalRequest};
use writ_broker::approval_store::RequestRecorded;
use writ_broker::clock::{ClockEvent, ClockEventKind};
use writ_broker::execute::{Evidence, TxName, TxRecord};
use writ_broker::human::SubjectId;
use writ_broker::store::{LedgerStore, StoreError, Timestamp, TxFailure, TxStage};
use writ_broker::writ_kernel::json;
use writ_ledger_postgres::{
    Admission, FenceReceipt, MigrationBinding, MigrationStore, PostgresLedger,
};

const FIRST: &str = "093fd24a-7c43-404d-884c-067a818e2bb4";
const SECOND: &str = "cfd8fafa-33d1-4c58-b132-1e100059460b";

fn io_error(error: impl Display) -> io::Error {
    io::Error::other(error.to_string())
}

fn inputs() -> io::Result<(Config, Vec<u8>)> {
    let config = std::env::var("WRIT_M10_TEST_POSTGRES_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let ca = std::fs::read(
        std::env::var_os("WRIT_M10_TEST_POSTGRES_CA")
            .ok_or_else(|| io::Error::other("WRIT_M10_TEST_POSTGRES_CA is required"))?,
    )?;
    Ok((config, ca))
}

fn store(config: &Config, ca: &[u8], project: &str) -> io::Result<MigrationStore> {
    MigrationStore::connect_tls(config, ca, binding(project)?).map_err(io_error)
}

fn binding(project: &str) -> io::Result<MigrationBinding> {
    MigrationBinding::new(
        "integration".into(),
        project.into(),
        "a".repeat(64),
        "b".repeat(64),
    )
    .map_err(io_error)
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn admission_fence_and_exact_discovery_survive_reconnection() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let before = Instant::now();
    let mut migration = store(&config, &ca, "admission")?;
    eprintln!("initial TLS/SCRAM connection: {:?}", before.elapsed());
    assert_eq!(
        migration.read_admission(None).map_err(io_error)?,
        Some(Admission {
            epoch: 1,
            admitted_epoch: None
        })
    );
    assert_eq!(migration.record_admission(2).map_err(io_error)?, None);
    let first_admission = migration.record_admission(1).map_err(io_error)?;
    assert_eq!(
        first_admission,
        Some(Admission {
            epoch: 1,
            admitted_epoch: Some(1)
        })
    );
    let first = migration.advance_fence(1, FIRST).map_err(io_error)?;
    assert_eq!(
        first,
        Some(FenceReceipt {
            predecessor_epoch: 1,
            successor_epoch: 2
        })
    );
    assert_eq!(migration.advance_fence(1, SECOND).map_err(io_error)?, None);
    assert_eq!(
        migration.advance_fence(2, SECOND).map_err(io_error)?,
        Some(FenceReceipt {
            predecessor_epoch: 2,
            successor_epoch: 3
        })
    );
    drop(migration);

    let before = Instant::now();
    let mut recovered = store(&config, &ca, "admission")?;
    let discovered = recovered
        .discover_fence(Some(3), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| io::Error::other("missing exact inventory"))?;
    eprintln!(
        "fresh TLS connection and exact receipt lookup: {:?}",
        before.elapsed()
    );
    assert_eq!(
        discovered.admission,
        Admission {
            epoch: 3,
            admitted_epoch: Some(1)
        }
    );
    assert_eq!(discovered.receipt, first);
    assert_eq!(recovered.advance_fence(1, FIRST).map_err(io_error)?, first);
    assert_eq!(recovered.advance_fence(2, FIRST).map_err(io_error)?, None);
    assert_eq!(
        recovered
            .discover_fence(Some(2), 1, FIRST)
            .map_err(io_error)?,
        None
    );
    let unrelated = recovered
        .discover_fence(Some(3), 1, SECOND)
        .map_err(io_error)?
        .and_then(|discovery| discovery.receipt);
    assert_eq!(unrelated, None);
    assert!(recovered.advance_fence(3, "invalid uuid").is_err());
    assert_eq!(
        recovered.read_admission(Some(3)).map_err(io_error)?,
        Some(discovered.admission)
    );
    let mut missing = store(&config, &ca, "nonexistent")?;
    assert_eq!(missing.read_admission(None).map_err(io_error)?, None);
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn authenticated_transport_rejects_untrusted_roots_and_hostnames() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let wrong_ca = std::fs::read(
        std::env::var_os("WRIT_M10_TEST_POSTGRES_WRONG_CA")
            .ok_or_else(|| io::Error::other("WRIT_M10_TEST_POSTGRES_WRONG_CA is required"))?,
    )?;
    assert!(store(&config, &wrong_ca, "admission").is_err());
    let mut wrong_host = Config::new();
    wrong_host
        .host("127.0.0.1")
        .port(config.get_ports().first().copied().unwrap_or(5432))
        .user(
            config
                .get_user()
                .ok_or_else(|| io::Error::other("missing user"))?,
        )
        .dbname(
            config
                .get_dbname()
                .ok_or_else(|| io::Error::other("missing database"))?,
        )
        .password(
            config
                .get_password()
                .ok_or_else(|| io::Error::other("missing password"))?,
        );
    assert!(store(&wrong_host, &ca, "admission").is_err());
    store(&config, &ca, "admission")?;
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn live_admission_replay_contention_measurement() -> io::Result<()> {
    const OPERATIONS: usize = 1_000;
    let (config, ca) = inputs()?;
    let mut seed = store(&config, &ca, "replay")?;
    let expected = seed.record_admission(1).map_err(io_error)?;
    assert_eq!(
        expected,
        Some(Admission {
            epoch: 1,
            admitted_epoch: Some(1)
        })
    );
    for clients in [1, 8] {
        let gate = Arc::new(Barrier::new(clients + 1));
        let connections = (0..clients)
            .map(|_| store(&config, &ca, "replay"))
            .collect::<io::Result<Vec<_>>>()?;
        let threads = connections
            .into_iter()
            .map(|mut connection| {
                let gate = Arc::clone(&gate);
                thread::spawn(move || {
                    gate.wait();
                    let mut timings = Vec::with_capacity(OPERATIONS);
                    for _ in 0..OPERATIONS {
                        let started = Instant::now();
                        assert_eq!(connection.record_admission(1).map_err(io_error)?, expected);
                        timings.push(started.elapsed());
                    }
                    Ok::<_, io::Error>(timings)
                })
            })
            .collect::<Vec<_>>();
        let start = Instant::now();
        gate.wait();
        let mut timings = Vec::with_capacity(clients * OPERATIONS);
        for thread in threads {
            timings.extend(
                thread
                    .join()
                    .map_err(|_| io::Error::other("worker failed"))??,
            );
        }
        let wall = start.elapsed().as_secs_f64();
        timings.sort_unstable();
        let count = timings.len();
        let mean = timings.iter().sum::<Duration>().as_secs_f64() / count as f64;
        eprintln!(
            "{clients} clients, {count} TLS transactions, {:.0} tx/s, mean {:.3} ms, p95 {:.3} ms",
            count as f64 / wall,
            mean * 1_000.0,
            timings[count * 95 / 100 - 1].as_secs_f64() * 1_000.0,
        );
    }
    #[cfg(target_os = "linux")]
    if let Ok(status) = std::fs::read_to_string("/proc/self/status") {
        if let Some(peak) = status.lines().find(|line| line.starts_with("VmHWM:")) {
            eprintln!("benchmark client process peak RSS ({})", peak.trim());
        }
    }
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn broker_time_floor_and_audit_remain_scoped_and_fenced() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let worker_config = std::env::var("WRIT_M10_TEST_POSTGRES_WORKER_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let mut migration = store(&config, &ca, "worker")?;
    assert!(PostgresLedger::connect_tls(&worker_config, &ca, binding("worker")?, 1).is_err());
    assert!(migration.record_admission(1).map_err(io_error)?.is_some());
    let mut unrelated = store(&config, &ca, "other")?;
    assert!(unrelated.record_admission(1).map_err(io_error)?.is_some());
    assert!(PostgresLedger::connect_tls(&worker_config, &ca, binding("other")?, 1).is_err());
    assert!(PostgresLedger::connect_tls(&config, &ca, binding("worker")?, 1).is_err());

    let mut first = PostgresLedger::connect_tls(&worker_config, &ca, binding("worker")?, 1)
        .map_err(io_error)?;
    assert_eq!(first.time_floor().map_err(io_error)?, None);
    let time = Timestamp::parse_rfc3339("2026-12-07T12:00:00.123456789Z")
        .ok_or_else(|| io::Error::other("invalid fixture time"))?;
    assert_eq!(first.raise_time_floor(time).map_err(io_error)?, time);
    assert_eq!(
        first
            .raise_time_floor(time.plus_seconds(-1))
            .map_err(io_error)?,
        time
    );
    first.record_refusal("TEST_FIRST_OWNER").map_err(io_error)?;
    first
        .record_clock_event(&ClockEvent {
            kind: ClockEventKind::Startup,
            effective: Some(time),
            wall: Some(time),
            floor: Some(time),
            operator: None,
        })
        .map_err(io_error)?;

    assert!(migration
        .advance_fence(1, FIRST)
        .map_err(io_error)?
        .is_some());
    assert!(matches!(
        first.time_floor(),
        Err(StoreError::Fenced { mine: 1, stored: 2 })
    ));
    assert!(matches!(
        first.raise_time_floor(time.plus_seconds(60)),
        Err(StoreError::Fenced { mine: 1, stored: 2 })
    ));
    assert!(matches!(
        first.record_refusal("TEST_STALE_OWNER"),
        Err(StoreError::Fenced { mine: 1, stored: 2 })
    ));
    let mut successor = PostgresLedger::connect_tls(&worker_config, &ca, binding("worker")?, 2)
        .map_err(io_error)?;
    assert_eq!(successor.time_floor().map_err(io_error)?, Some(time));
    successor
        .record_refusal("TEST_SUCCESSOR")
        .map_err(io_error)?;
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn competing_fence_advances_preserve_one_exact_receipt() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let gate = Arc::new(Barrier::new(2));
    let operations = [FIRST, SECOND];
    let connections = operations
        .into_iter()
        .map(|operation| Ok((operation, store(&config, &ca, "race")?)))
        .collect::<io::Result<Vec<_>>>()?;
    let competing = connections
        .into_iter()
        .map(|(operation, mut connection)| {
            let gate = Arc::clone(&gate);
            thread::spawn(move || {
                gate.wait();
                connection.advance_fence(1, operation).map_err(io_error)
            })
        })
        .collect::<Vec<_>>();
    let outcomes = competing
        .into_iter()
        .map(|thread| {
            thread
                .join()
                .map_err(|_| io::Error::other("worker failed"))?
        })
        .collect::<io::Result<Vec<_>>>()?;
    assert_eq!(outcomes.iter().flatten().count(), 1);
    let mut discovery = store(&config, &ca, "race")?;
    for (operation, outcome) in operations.into_iter().zip(outcomes) {
        let record = discovery
            .discover_fence(Some(2), 1, operation)
            .map_err(io_error)?
            .ok_or_else(|| io::Error::other("missing race scope"))?;
        assert_eq!(record.receipt, outcome);
    }
    Ok(())
}

#[test]
#[ignore = "run separately after a disposable database restart"]
fn restarted_server_retains_the_fence_audit_and_exact_time_floor() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let worker_config = std::env::var("WRIT_M10_TEST_POSTGRES_WORKER_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let before = Instant::now();
    let mut migration = store(&config, &ca, "worker")?;
    let record = migration
        .discover_fence(Some(2), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| io::Error::other("missing restarted scope"))?;
    assert_eq!(
        record.admission,
        Admission {
            epoch: 2,
            admitted_epoch: Some(1)
        }
    );
    assert_eq!(
        record.receipt,
        Some(FenceReceipt {
            predecessor_epoch: 1,
            successor_epoch: 2
        })
    );
    let worker = PostgresLedger::connect_tls(&worker_config, &ca, binding("worker")?, 2)
        .map_err(io_error)?;
    assert_eq!(
        worker.time_floor().map_err(io_error)?,
        Timestamp::parse_rfc3339("2026-12-07T12:00:00.123456789Z")
    );
    eprintln!(
        "post-restart TLS reconnection and exact state readback: {:?}",
        before.elapsed()
    );
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn failed_fence_receipt_insert_rolls_back_the_advance() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let mut migration = store(&config, &ca, "rollback")?;
    let failure = migration
        .advance_fence(1, FIRST)
        .err()
        .ok_or_else(|| io::Error::other("fixture failure was not propagated"))?;
    assert_eq!(failure.stage, TxStage::Body);
    assert!(!failure.outcome_unknown);
    let state = migration
        .discover_fence(Some(1), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| io::Error::other("epoch changed despite rollback"))?;
    assert_eq!(state.receipt, None);
    assert_eq!(
        migration.advance_fence(1, SECOND).map_err(io_error)?,
        Some(FenceReceipt {
            predecessor_epoch: 1,
            successor_epoch: 2
        }),
    );
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn failed_commit_requires_exact_discovery_on_a_fresh_connection() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let mut migration = store(&config, &ca, "commit-failure")?;
    let failure = migration
        .advance_fence(1, FIRST)
        .err()
        .ok_or_else(|| io::Error::other("expected deferred commit failure"))?;
    assert_eq!(failure.stage, TxStage::Commit);
    assert!(failure.outcome_unknown);
    drop(migration);

    let mut recovered = store(&config, &ca, "commit-failure")?;
    let state = recovered
        .discover_fence(Some(1), 1, FIRST)
        .map_err(io_error)?
        .ok_or_else(|| io::Error::other("missing exact binding after commit error"))?;
    assert_eq!(state.receipt, None);
    assert_eq!(
        recovered.advance_fence(1, SECOND).map_err(io_error)?,
        Some(FenceReceipt {
            predecessor_epoch: 1,
            successor_epoch: 2
        }),
    );
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn refuses_read_only_session_for_current_authority_reads() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let read_only = std::env::var("WRIT_M10_TEST_POSTGRES_READONLY_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    assert!(store(&read_only, &ca, "admission").is_err());
    store(&config, &ca, "admission")?;
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn empty_admission_result_rolls_back_the_transaction() -> io::Result<()> {
    let (config, ca) = inputs()?;
    let mut migration = store(&config, &ca, "no-admission")?;
    assert_eq!(migration.record_admission(1).map_err(io_error)?, None);
    assert_eq!(
        migration.read_admission(Some(1)).map_err(io_error)?,
        Some(Admission {
            epoch: 1,
            admitted_epoch: None
        })
    );
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn records_pending_approval_and_preserves_existing_decisions() -> io::Result<()> {
    let (migrator, ca) = inputs()?;
    let worker_config = std::env::var("WRIT_M10_TEST_POSTGRES_WORKER_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let worker = PostgresLedger::connect_tls(&worker_config, &ca, binding("approval")?, 1)
        .map_err(io_error)?;
    let request = |id: &str, project: &str, resource: &str| {
        ApprovalRequest::new(NewApprovalRequest {
            request_id: id.into(),
            tenant_id: "integration".into(),
            project_id: project.into(),
            requester: SubjectId::new("fixture", "requester"),
            agent: None,
            action_kind: "fs.write".into(),
            canonical_resource_id: resource.into(),
            action_digest: "action".into(),
            action: json::obj([("kind", json::s("fs.write"))]),
            capabilities: vec![],
            policy_bundle_sha: "policy".into(),
            request_fingerprint: "request-fingerprint".into(),
            created_at: Timestamp::parse_strict("2026-12-07T00:00:00Z")
                .ok_or_else(|| io::Error::other("invalid fixture time"))?,
            expires_at: Timestamp::parse_strict("2026-12-08T00:00:00Z")
                .ok_or_else(|| io::Error::other("invalid fixture time"))?,
            required_approvers: 1,
        })
        .map_err(|_| io::Error::other("invalid conventional approval request"))
    };
    let original = request("pending", "approval", "original")?;
    assert_eq!(
        worker
            .record_approval_request(&original)
            .map_err(io_error)?,
        RequestRecorded::Created
    );
    assert_eq!(
        worker
            .record_approval_request(&request("pending", "approval", "changed")?)
            .map_err(io_error)?,
        RequestRecorded::Exists(ApprovalStatus::Pending)
    );
    assert_eq!(
        worker
            .record_approval_request(&request("denied", "approval", "changed")?)
            .map_err(io_error)?,
        RequestRecorded::Exists(ApprovalStatus::Denied)
    );
    for conflict in [
        request("other-scope", "approval", "private")?,
        request("wrong", "wrong-project", "private")?,
    ] {
        let failure = worker
            .record_approval_request(&conflict)
            .err()
            .ok_or_else(|| io::Error::other("cross-project approval allowed"))?;
        assert_eq!(failure.error.code(), StoreError::STATE_CONFLICT);
    }
    let failure = worker
        .record_approval_request(&request("broken-event", "approval", "original")?)
        .err()
        .ok_or_else(|| io::Error::other("suppressed event committed"))?;
    assert_eq!(failure.stage, TxStage::Body);
    let contenders = (0..2)
        .map(|_| {
            PostgresLedger::connect_tls(&worker_config, &ca, binding("approval")?, 1)
                .map_err(io_error)
        })
        .collect::<io::Result<Vec<_>>>()?;
    let race = request("approval-race", "approval", "original")?;
    let barrier = Barrier::new(contenders.len());
    let outcomes = thread::scope(|scope| {
        let handles = contenders
            .into_iter()
            .map(|ledger| {
                let (barrier, race) = (&barrier, &race);
                scope.spawn(move || {
                    barrier.wait();
                    ledger.record_approval_request(race).map_err(io_error)
                })
            })
            .collect::<Vec<_>>();
        handles
            .into_iter()
            .map(|handle| {
                handle
                    .join()
                    .map_err(|_| io::Error::other("worker failed"))?
            })
            .collect::<io::Result<Vec<_>>>()
    })?;
    assert_eq!(outcomes.len(), 2);
    assert!(outcomes.contains(&RequestRecorded::Created));
    assert!(outcomes.contains(&RequestRecorded::Exists(ApprovalStatus::Pending)));
    let mut migration = store(&migrator, &ca, "approval")?;
    assert!(migration
        .advance_fence(1, FIRST)
        .map_err(io_error)?
        .is_some());
    let failure = worker
        .record_approval_request(&original)
        .err()
        .ok_or_else(|| io::Error::other("stale approval operation allowed"))?;
    assert_eq!(failure.error, StoreError::Fenced { mine: 1, stored: 2 });
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn failure_audit_is_atomic_and_fenced() -> io::Result<()> {
    let (migrator, ca) = inputs()?;
    let config = std::env::var("WRIT_M10_TEST_POSTGRES_WORKER_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    let ledger = PostgresLedger::connect_tls(&config, &ca, binding("failure-audit")?, 1)
        .map_err(io_error)?;
    let failure = |code: &str| {
        Evidence {
            transactions: vec![
                TxRecord {
                    name: TxName::Reserve,
                    committed: true,
                    failure: None,
                },
                TxRecord {
                    name: TxName::Dispatch,
                    committed: true,
                    failure: None,
                },
                TxRecord {
                    name: TxName::Adapter,
                    committed: false,
                    failure: Some(TxFailure::effect_unknown(StoreError::Unavailable {
                        category: "effect".into(),
                        code: code.into(),
                    })),
                },
            ],
        }
        .failure_record()
        .ok_or_else(|| io::Error::other("missing failure"))
    };
    ledger
        .record_failure(StoreError::EXTERNAL_CODE, &failure("TRANSPORT")?)
        .map_err(io_error)?;
    assert!(ledger
        .record_failure(StoreError::EXTERNAL_CODE, &failure("SUPPRESSED")?)
        .is_err());
    let mut migration = store(&migrator, &ca, "failure-audit")?;
    assert!(migration
        .advance_fence(1, FIRST)
        .map_err(io_error)?
        .is_some());
    assert_eq!(
        ledger.record_failure(StoreError::EXTERNAL_CODE, &failure("STALE")?),
        Err(StoreError::Fenced { mine: 1, stored: 2 })
    );
    Ok(())
}
