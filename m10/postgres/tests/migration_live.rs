//! Conventional PostgreSQL TLS tests for a fresh disposable database.

use std::fmt::Display;
use std::io;
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant};

#[path = "support/transport.rs"]
mod transport;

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

mod support {
    pub(super) mod m4_channel;
}
use support::m4_channel;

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
    let mut worker = PostgresLedger::connect_tls(&worker_config, &ca, binding("approval")?, 1)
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
            expires_at: Timestamp::parse_rfc3339("2026-12-08T00:00:00.000000001Z")
                .ok_or_else(|| io::Error::other("invalid fixture time"))?,
            required_approvers: 1,
        })
        .map_err(|_| io::Error::other("invalid conventional approval request"))
    };
    let original = request("pending", "approval", "original")?;
    let mut delegated_fields = original.fields().clone();
    delegated_fields.agent = Some(SubjectId::new("fixture", "agent"));
    let delegation = json::obj([
        ("contract", json::s("writ-approval-lineage/1")),
        ("lineage", json::s(&format!("sha256:{}", "e".repeat(64)))),
        (
            "binding",
            json::obj([
                ("tenant", json::s("integration")),
                ("project", json::s("approval")),
                ("realm", json::s("fixture")),
            ]),
        ),
        (
            "members",
            json::Value::Arr(vec![json::obj([
                ("principal", json::s("requester")),
                ("agent", json::s("agent")),
            ])]),
        ),
    ]);
    let delegated = ApprovalRequest::new(delegated_fields)
        .and_then(|request| request.with_session_lineage(&delegation))
        .map_err(|_| io::Error::other("invalid delegated approval fixture"))?;
    let failure = worker
        .record_approval_request(&delegated)
        .err()
        .ok_or_else(|| io::Error::other("delegated request used ordinary approval writer"))?;
    assert_eq!(failure.error.code(), StoreError::STATE_CONFLICT);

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
    assert!(worker.expire_pending_approvals().is_err());
    let before = Timestamp::parse_strict("2026-12-08T00:00:00Z")
        .ok_or_else(|| io::Error::other("invalid fixture time"))?;
    worker.raise_time_floor(before).map_err(io_error)?;
    assert_eq!(worker.expire_pending_approvals().map_err(io_error)?, 0);
    worker
        .raise_time_floor(original.expires_at())
        .map_err(io_error)?;
    let other = PostgresLedger::connect_tls(&worker_config, &ca, binding("approval")?, 1)
        .map_err(io_error)?;
    let barrier = Barrier::new(2);
    let mut counts = thread::scope(|scope| {
        let a = scope.spawn(|| {
            barrier.wait();
            worker.expire_pending_approvals()
        });
        barrier.wait();
        let b = other.expire_pending_approvals().map_err(io_error)?;
        Ok::<_, io::Error>([
            a.join()
                .map_err(|_| io::Error::other("expiry worker failed"))?
                .map_err(io_error)?,
            b,
        ])
    })?;
    counts.sort();
    assert_eq!(counts, [0, 2]);
    assert_eq!(
        other.record_approval_request(&original).map_err(io_error)?,
        RequestRecorded::Exists(ApprovalStatus::Expired)
    );
    assert_eq!(other.expire_pending_approvals().map_err(io_error)?, 0);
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
    assert!(worker.expire_pending_approvals().is_err());
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn failure_audit_is_atomic_and_fenced() -> io::Result<()> {
    let (migrator, ca) = inputs()?;
    let mut config = std::env::var("WRIT_M10_TEST_POSTGRES_WORKER_DSN")
        .map_err(io_error)?
        .parse::<Config>()
        .map_err(io_error)?;
    config.application_name("writ-disposable-fenced-audit");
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
    transport::terminate("writ-disposable-fenced-audit", 1)?;
    // A read can discover the closed socket. The following write must reach
    // the successor and refuse the original epoch on the replacement session.
    let _ = ledger.time_floor();
    assert_eq!(
        ledger.record_failure(StoreError::EXTERNAL_CODE, &failure("STALE")?),
        Err(StoreError::Fenced { mine: 1, stored: 2 })
    );
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn registry_preserves_immutable_material_and_orders_global_revocations() -> io::Result<()> {
    use writ_broker::keys::{
        Admission as KeyAdmission, KeyId, KeyPurpose, KeyRegistry, KeyRevocation, KeyRevocations,
        MaterialDigest, OsActor,
    };
    let (migrator, ca) = inputs()?;
    let open = |variable, project| -> io::Result<PostgresLedger> {
        let config = std::env::var(variable)
            .map_err(io_error)?
            .parse::<Config>()
            .map_err(io_error)?;
        PostgresLedger::connect_tls(&config, &ca, binding(project)?, 1).map_err(io_error)
    };
    let custodian = open("WRIT_M10_TEST_POSTGRES_WORKER_DSN", "key-custodian")?;
    let consumer = open("WRIT_M10_TEST_POSTGRES_TAKEOVER_DSN", "key-consumer")?;
    let mut writer = &custodian;
    let mut reader = &consumer;
    let id = KeyId::parse("ingress/alpha")
        .ok_or_else(|| io::Error::other("invalid fixture ingress ID"))?;
    let alias = KeyId::parse("permit/alternate")
        .ok_or_else(|| io::Error::other("invalid fixture permit ID"))?;
    let digest = MaterialDigest::of(b"conventional registry input");
    let replacement = MaterialDigest::of(b"replacement input");
    let preempted = MaterialDigest::of(b"unregistered input");
    let ingress = KeyPurpose::Ingress;
    let permit = KeyPurpose::Permit;
    assert!(reader.admit(&id, ingress, &digest).is_err());
    assert!(open("WRIT_M10_TEST_POSTGRES_TAKEOVER_DSN", "key-custodian").is_err());
    assert_eq!(
        writer.admit(&id, ingress, &digest),
        Ok(KeyAdmission::Admitted)
    );
    assert_eq!(
        writer.admit(&id, ingress, &digest),
        Ok(KeyAdmission::Admitted)
    );
    assert_eq!(
        writer.admit(&id, ingress, &replacement),
        Ok(KeyAdmission::IdConflict)
    );
    assert_eq!(
        writer.admit(&alias, permit, &digest),
        Ok(KeyAdmission::MaterialConflict)
    );
    assert_eq!(reader.is_revoked(&id, &digest), Ok(false));

    let actor = OsActor {
        uid: 12345,
        pid: 4321,
    };
    let revoked_at = Timestamp::parse_strict("2026-12-08T00:00:00Z")
        .ok_or_else(|| io::Error::other("invalid fixture clock"))?;
    let revocation = KeyRevocation {
        key_id: id.clone(),
        material: digest.clone(),
        purpose: ingress,
        revoked_at,
        actor: actor
            .document()
            .ok_or_else(|| io::Error::other("invalid fixture peer"))?,
        reason: "original".into(),
    };
    assert!(reader.revoke(revocation.clone()).is_err());
    assert!(writer
        .revoke(KeyRevocation {
            actor: "unbound".into(),
            ..revocation.clone()
        })
        .is_err());
    assert!(writer
        .revoke(KeyRevocation {
            material: replacement.clone(),
            ..revocation.clone()
        })
        .is_err());
    assert_eq!(writer.revoke(revocation.clone()), Ok(()));
    assert_eq!(
        writer.revoke(KeyRevocation {
            reason: "replay".into(),
            ..revocation
        }),
        Ok(())
    );
    assert_eq!(reader.is_revoked(&alias, &digest), Ok(true));
    assert_eq!(reader.is_revoked(&id, &replacement), Ok(true));
    assert_eq!(
        writer.admit(&alias, permit, &digest),
        Ok(KeyAdmission::Revoked)
    );
    assert_eq!(
        custodian.revoke_key_material(&preempted, ingress, revoked_at, &actor, "before load"),
        Ok(())
    );
    assert!(custodian
        .revoke_key_material(&preempted, permit, revoked_at, &actor, "other purpose")
        .is_err());
    assert_eq!(
        writer.admit(&alias, permit, &preempted),
        Ok(KeyAdmission::Revoked)
    );

    let mut migration = store(&migrator, &ca, "key-custodian")?;
    assert!(migration
        .advance_fence(1, FIRST)
        .map_err(io_error)?
        .is_some());
    assert!(writer.admit(&alias, permit, &replacement).is_err());
    assert!(writer.is_revoked(&id, &digest).is_err());
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn broker_reserves_allows_and_replays_terminal_receipts_under_current_authorities() -> io::Result<()>
{
    use writ_broker::clock::FixedClock;
    use writ_broker::grants::{GrantService, Replay, ReserveOutcome};
    use writ_broker::ingress::{verify_ingress_keyed, IngressBindings, Seal};
    use writ_broker::keys::{
        Admission as KeyAdmission, IngressKey, KeyId, KeyPurpose, KeyRegistry, KeyValidity,
        Material, MaterialDigest, MemoryKeySource, OsActor,
    };
    use writ_broker::policy::{ActivePolicy, PolicyState};
    use writ_broker::refusal::Refusal;
    use writ_broker::writ_kernel::{contracts::StateRevision, policy::load_bundle};

    let fixture = || io::Error::other("invalid M0 replay fixture");
    let (_, ca) = inputs()?;
    let config: Config = std::env::var("WRIT_M10_TEST_POSTGRES_WORKER_DSN")
        .map_err(io_error)?
        .parse()
        .map_err(io_error)?;
    let binding = MigrationBinding::new(
        "fixture-tenant".into(),
        "fixture-project".into(),
        "a".repeat(64),
        "b".repeat(64),
    )
    .map_err(io_error)?;
    let ledger = PostgresLedger::connect_tls(&config, &ca, binding.clone(), 1).map_err(io_error)?;
    let mut document = json::parse(include_bytes!(
        "../../../docs/contracts/fixtures/policy/m0-reference.bundle.json"
    ))
    .map_err(|_| fixture())?;
    let transition = json::parse(include_bytes!(
        "../../../m1/fixtures/transition/m1-transition.bundle.json"
    ))
    .map_err(|_| fixture())?;
    let json::Value::Obj(fields) = &mut document else {
        return Err(fixture());
    };
    fields.insert(
        "workflow_protection".into(),
        transition
            .get("workflow_protection")
            .ok_or_else(fixture)?
            .clone(),
    );
    let active = ActivePolicy::new(PolicyState::loaded(
        load_bundle(&document).map_err(|_| fixture())?,
    ));
    let cases = json::parse(include_bytes!(
        "../../../docs/contracts/fixtures/decisions/m0-golden.json"
    ))
    .map_err(|_| fixture())?;
    let request = cases.get("base_request").ok_or_else(fixture)?;
    let at = Timestamp::parse_strict("2026-11-05T12:00:00Z").ok_or_else(fixture)?;
    let validity = KeyValidity::new(at, at.plus_seconds(600)).ok_or_else(fixture)?;
    let clock = FixedClock::new(at);
    let broker = GrantService::new(&active, &clock, &ledger);
    let key = KeyId::parse("ingress/receipt").ok_or_else(fixture)?;
    let digest = MaterialDigest::of(&[0x12; 32]);
    let mut writer = &ledger;
    let mut source = MemoryKeySource::new(0);
    assert!(source.insert(
        key.clone(),
        Material::new(KeyPurpose::Ingress, vec![0x12; 32]).map_err(|_| fixture())?,
        validity
    ));
    let permit_key = KeyId::parse("permit/effects").ok_or_else(fixture)?;
    assert!(source.insert(
        permit_key.clone(),
        Material::new(KeyPurpose::Permit, vec![0x53; 32]).map_err(|_| fixture())?,
        validity
    ));
    assert_eq!(
        writer.admit(
            &permit_key,
            KeyPurpose::Permit,
            &MaterialDigest::of(&[0x53; 32])
        ),
        Ok(KeyAdmission::Admitted)
    );
    let adapter = "writ-host-adapter:fixture";
    let mut bindings = IngressBindings::new();
    assert!(bindings.bind(adapter, key.clone()));
    let material = IngressKey::from_bytes(vec![0x12; 32]).map_err(|_| fixture())?;
    let reserve = |request: &json::Value| -> io::Result<_> {
        let seal = Seal::create_keyed(request, adapter, &key, &material).ok_or_else(fixture)?;
        let verified =
            verify_ingress_keyed(request, Some(&seal.to_value()), &source, &bindings, at)
                .map_err(io_error)?;
        Ok(broker.reserve(&verified, StateRevision::new(5).ok_or_else(fixture)?, None))
    };
    assert_eq!(reserve(request)?, Err(Refusal::IngressUnauthenticated));
    assert_eq!(
        writer.admit(&key, KeyPurpose::Ingress, &digest),
        Ok(KeyAdmission::Admitted)
    );
    assert_eq!(
        reserve(request)?,
        Ok(ReserveOutcome::Replayed(Replay::EffectCompleted))
    );
    let mut altered = request.clone();
    let json::Value::Obj(ref mut fields) = altered else {
        return Err(fixture());
    };
    fields.insert("request_id".into(), json::s("changed-request"));
    assert_eq!(reserve(&altered)?, Err(Refusal::IdempotencyConflict));
    if let json::Value::Obj(ref mut fields) = altered {
        fields.insert("idempotency_key".into(), json::s("new-receipt"));
    }
    assert!(matches!(
        reserve(&altered)?,
        Err(Refusal::LedgerUnavailable(_))
    ));
    use writ_broker::workflow::{
        AdminOperation, AdminPresentation, AdminRefusal, AdminRequest, AuthorizedOperator,
        WorkflowAuthority,
    };
    struct PolicyOperator;
    impl WorkflowAuthority for PolicyOperator {
        fn authorize(
            &self,
            presentation: &AdminPresentation<'_>,
            operation: AdminOperation,
            tenant: &str,
            project: &str,
        ) -> Result<AuthorizedOperator, AdminRefusal> {
            if presentation.credential != b"fixture-proof" {
                return Err(AdminRefusal::Unauthenticated);
            }
            if !matches!(
                operation,
                AdminOperation::ActivateAcceptancePolicy
                    | AdminOperation::CreateWorkflow
                    | AdminOperation::UpdateArtifact
            ) || tenant != "fixture-tenant"
                || project != "fixture-project"
            {
                return Err(AdminRefusal::Unauthorized);
            }
            Ok(AuthorizedOperator {
                id: presentation.operator.into(),
                channel: presentation.channel.into(),
                issuer: "fixture-ops".into(),
                evidence_ref: "fixture-approved-policy".into(),
            })
        }
    }
    let acceptance_login = inputs()?.0;
    let acceptance_ledger = PostgresLedger::connect_tls(&acceptance_login, &ca, binding.clone(), 1)
        .map_err(io_error)?;
    let acceptance_admin = GrantService::new(&active, &clock, &acceptance_ledger);
    let presentation = AdminPresentation {
        channel: "integration",
        operator: "fixture-operator",
        credential: b"fixture-proof",
    };
    let requirements = json::parse(format!(r#"{{"acceptance_policy_id":"review","acceptance_policy_version":"1","acceptance_policy_bundle_sha":"sha256:{}","criteria":[{{"criterion_id":"build","required_class":"mechanical"}}]}}"#,"a".repeat(64)).as_bytes()).map_err(|_|fixture())?;
    let change = |required: bool| AdminRequest::ActivateAcceptancePolicy {
        tenant_id: "fixture-tenant".into(),
        project_id: "fixture-project".into(),
        requirements: requirements.clone(),
        effect_prerequisites: if required {
            vec![("file.write".into(), vec!["accepted".into()])]
        } else {
            vec![]
        },
    };
    assert!(matches!(
        broker.activate_acceptance_policy(&PolicyOperator, &presentation, 0, change(true)),
        Err(Refusal::LedgerUnavailable(_))
    ));
    assert_eq!(
        acceptance_admin.activate_acceptance_policy(
            &PolicyOperator,
            &AdminPresentation {
                credential: b"wrong",
                ..presentation
            },
            0,
            change(true)
        ),
        Err(Refusal::OperatorUnauthenticated)
    );
    assert_eq!(
        acceptance_admin.activate_acceptance_policy(
            &PolicyOperator,
            &presentation,
            0,
            change(true)
        ),
        Ok(1)
    );
    assert_eq!(
        acceptance_admin.activate_acceptance_policy(
            &PolicyOperator,
            &presentation,
            0,
            change(true)
        ),
        Ok(1)
    );
    assert_eq!(reserve(&altered)?, Err(Refusal::PromotionReceiptInvalid));
    assert_eq!(
        reserve(request)?,
        Ok(ReserveOutcome::Replayed(Replay::EffectCompleted))
    );
    assert!(matches!(
        acceptance_admin.activate_acceptance_policy(
            &PolicyOperator,
            &presentation,
            0,
            change(false)
        ),
        Err(Refusal::RevisionConflict(_))
    ));
    assert_eq!(
        acceptance_admin.activate_acceptance_policy(
            &PolicyOperator,
            &presentation,
            1,
            change(false)
        ),
        Ok(2)
    );
    assert!(matches!(
        reserve(&altered)?,
        Err(Refusal::LedgerUnavailable(_))
    ));
    let policy_config: Config = std::env::var("WRIT_M10_TEST_POSTGRES_TAKEOVER_DSN")
        .map_err(io_error)?
        .parse()
        .map_err(io_error)?;
    let custodian =
        PostgresLedger::connect_tls(&policy_config, &ca, binding.clone(), 1).map_err(io_error)?;
    let runtime2 =
        PostgresLedger::connect_tls(&config, &ca, binding.clone(), 1).map_err(io_error)?;
    let selected = load_bundle(&document).map_err(|_| fixture())?.sha;
    assert!(ledger
        .publish_current_authorization(&active.shared(), Some(selected.as_str()), 0)
        .is_err());
    assert_eq!(
        custodian
            .publish_current_authorization(&active.shared(), Some("different"), 0)
            .map_err(io_error)?,
        None
    );
    for _ in 0..2 {
        assert_eq!(
            custodian
                .publish_current_authorization(&active.shared(), Some(selected.as_str()), 0)
                .map_err(io_error)?,
            Some(1)
        );
    }
    let seal = Seal::create_keyed(&altered, adapter, &key, &material).ok_or_else(fixture)?;
    let verified = verify_ingress_keyed(&altered, Some(&seal.to_value()), &source, &bindings, at)
        .map_err(io_error)?;
    let broker2 = GrantService::new(&active, &clock, &runtime2);
    let revision = StateRevision::new(0).ok_or_else(fixture)?;
    let barrier = Barrier::new(2);
    let pair = thread::scope(|threads| {
        let one = threads.spawn(|| {
            barrier.wait();
            broker.reserve(&verified, revision, None)
        });
        barrier.wait();
        let two = broker2.reserve(&verified, revision, None);
        one.join().map(|one| [one, two])
    })
    .map_err(|_| fixture())?;
    assert!(pair.contains(&Ok(ReserveOutcome::Reserved)));
    assert!(pair.contains(&Ok(ReserveOutcome::Resumed)));
    let with_key = |id: &str| {
        let mut value = altered.clone();
        if let json::Value::Obj(fields) = &mut value {
            fields.insert("idempotency_key".into(), json::s(id));
        }
        value
    };
    let historical = with_key("historic-no-event");
    let historical_fp =
        writ_broker::ingress::RequestFingerprint::of(&historical).ok_or_else(fixture)?;
    let prior = runtime2
        .discover_execution("historic-no-event", historical_fp.as_str())
        .map_err(io_error)?
        .ok_or_else(fixture)?;
    assert_eq!(prior.status, writ_broker::grants::ReceiptStatus::Reserved);
    assert!(
        matches!(reserve(&historical)?,Err(Refusal::LedgerUnavailable(StoreError::Unavailable {code,..})) if code=="POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE")
    );
    let mut pinned = with_key("requires-stored-revision");
    if let json::Value::Obj(fields) = &mut pinned {
        fields.insert("expected_state_revision".into(), json::Value::Int(5));
    }
    assert!(matches!(
        reserve(&pinned)?,
        Err(Refusal::LedgerUnavailable(_))
    ));
    let failed = with_key("failed-event");
    assert!(matches!(
        reserve(&failed)?,
        Err(Refusal::LedgerUnavailable(_))
    ));
    let failed_fp = writ_broker::ingress::RequestFingerprint::of(&failed).ok_or_else(fixture)?;
    assert_eq!(
        runtime2
            .discover_execution("failed-event", failed_fp.as_str())
            .map_err(io_error)?,
        None
    );
    let mut publish = with_key("requires-a-grant");
    if let json::Value::Obj(fields) = &mut publish {
        let Some(json::Value::Obj(action)) = fields.get_mut("action") else {
            return Err(fixture());
        };
        action.insert("kind".into(), json::s("repository.publish"));
        let Some(json::Value::Obj(resource)) = action.get_mut("resource") else {
            return Err(fixture());
        };
        resource.insert(
            "canonical_resource_id".into(),
            json::s("repo:fixture-tenant/fixture-project/origin"),
        );
    }
    let grant = writ_broker::grants::GrantLabel::new("fixture-required").ok_or_else(fixture)?;
    let pseal = Seal::create_keyed(&publish, adapter, &key, &material).ok_or_else(fixture)?;
    let signed = verify_ingress_keyed(&publish, Some(&pseal.to_value()), &source, &bindings, at)
        .map_err(io_error)?;
    assert_eq!(
        broker.reserve(&signed, revision, None),
        Err(Refusal::ApprovalRequired)
    );
    assert_eq!(
        broker.reserve(&signed, revision, Some(&grant)),
        Err(Refusal::GrantUnknown)
    );
    assert_eq!(
        reserve(&with_key("quota-two"))?,
        Ok(ReserveOutcome::Reserved)
    );
    assert_eq!(
        reserve(&with_key("quota-three"))?,
        Ok(ReserveOutcome::Reserved)
    );
    assert!(
        matches!(reserve(&with_key("quota-full"))?,Err(Refusal::LedgerUnavailable(StoreError::Unavailable {code,..})) if code=="POSTGRES_QUOTA_EXCEEDED")
    );
    let durable = runtime2
        .discover_execution("new-receipt", verified.fingerprint().as_str())
        .map_err(io_error)?
        .ok_or_else(fixture)?;
    assert_eq!(durable.status, writ_broker::grants::ReceiptStatus::Reserved);
    assert_eq!(durable.permit_number, None);
    let dispatch = |value: &json::Value| -> io::Result<_> {
        let seal = Seal::create_keyed(value, adapter, &key, &material).ok_or_else(fixture)?;
        let verified = verify_ingress_keyed(value, Some(&seal.to_value()), &source, &bindings, at)
            .map_err(io_error)?;
        let hold = active.shared();
        let decision =
            writ_broker::authorize::authorize(&verified, &hold.trusted_inputs(revision), &clock)
                .map_err(io_error)?;
        Ok(ledger.dispatch_reserved_allow(&decision))
    };
    let dispatchable = with_key("quota-two");
    let permit = dispatch(&dispatchable)?
        .map_err(io_error)?
        .map_err(io_error)?;
    assert!(permit > 0);
    assert!(dispatch(&dispatchable)?.is_err());
    let dispatched_fp =
        writ_broker::ingress::RequestFingerprint::of(&dispatchable).ok_or_else(fixture)?;
    let mut coordinator_login: Config = std::env::var("WRIT_M10_TEST_POSTGRES_OBSERVER_DSN")
        .map_err(io_error)?
        .parse()
        .map_err(io_error)?;
    coordinator_login.application_name("writ-disposable-dispatch-bridge");
    let mut sink_login = coordinator_login.clone();
    sink_login.dbname("fixture_effect");
    let bridge = |identity: &str| {
        writ_ledger_postgres::DispatchBridge::connect_tls(
            &coordinator_login,
            &ca,
            &sink_login,
            &ca,
            binding.clone(),
            identity.to_owned(),
        )
        .map_err(io_error)
    };
    let mut forward = bridge("independent-test-sink")?;
    assert!(!bridge("other-sink")?
        .register_dispatch(1, "quota-two", dispatched_fp.as_str())
        .map_err(io_error)?);
    assert!(!forward
        .register_dispatch(2, "quota-two", dispatched_fp.as_str())
        .map_err(io_error)?);
    assert!(!forward
        .register_dispatch(1, "quota-three", dispatched_fp.as_str())
        .map_err(io_error)?);
    assert!(forward
        .register_dispatch(1, "quota-two", dispatched_fp.as_str())
        .map_err(io_error)?);
    assert!(bridge("independent-test-sink")?
        .register_dispatch(1, "quota-two", dispatched_fp.as_str())
        .map_err(io_error)?);
    transport::terminate("writ-disposable-dispatch-bridge", 2)?;
    // The coordinator and target discover transport loss independently. Every
    // retry forwards the permit discovered for the same committed dispatch.
    let mut recovered_binding = forward.register_dispatch(1, "quota-two", dispatched_fp.as_str());
    for _ in 0..2 {
        if recovered_binding.is_ok() {
            break;
        }
        recovered_binding = forward.register_dispatch(1, "quota-two", dispatched_fp.as_str());
    }
    assert!(recovered_binding.map_err(io_error)?);
    assert!(!forward
        .register_dispatch(2, "quota-two", dispatched_fp.as_str())
        .map_err(io_error)?);
    let committed = runtime2
        .discover_execution("quota-two", dispatched_fp.as_str())
        .map_err(io_error)?
        .ok_or_else(fixture)?;
    assert_eq!(committed.permit_number, Some(permit));
    assert_eq!(
        committed.status,
        writ_broker::grants::ReceiptStatus::Dispatched
    );
    assert_eq!(
        dispatch(&publish)?.map_err(io_error)?,
        Err(Refusal::ApprovalRequired)
    );
    use writ_broker::effects::EffectAdapter;
    use writ_broker::execute::{Broker, PermitKeys};
    let mut target_login = config.clone();
    target_login
        .dbname("fixture_effect")
        .application_name("writ-disposable-effect-reader");
    let forward = std::sync::Mutex::new(forward);
    let notify = |key: &str, fp: &str| {
        let mut bridge = forward.lock().map_err(|_| StoreError::Unavailable {
            category: "fixture".into(),
            code: "NOTIFICATION_FAILED".into(),
        })?;
        if bridge
            .register_dispatch(1, key, fp)
            .map_err(|error| error.error)?
        {
            Ok(())
        } else {
            Err(StoreError::Unavailable {
                category: "fixture".into(),
                code: "DISPATCH_ABSENT".into(),
            })
        }
    };
    let target_connection = || {
        writ_ledger_postgres::PostgresEffectAdapter::connect_tls(
            &target_login,
            &ca,
            binding.clone(),
            1,
            "independent-test-sink".into(),
            notify,
        )
        .map_err(io_error)
    };
    let target = target_connection()?;
    let second_target = target_connection()?;
    let keyed = PermitKeys::Keyed {
        source: &source,
        revocations: &writer,
    };
    use writ_ledger_postgres::PostgresWorker;
    let executor = PostgresWorker::new(&ledger, &target, &active, &clock, &source, &bindings)
        .map_err(io_error)?;
    let effect_request = with_key("quota-three");
    let seal = Seal::create_keyed(&effect_request, adapter, &key, &material).ok_or_else(fixture)?;
    let verified_effect = verify_ingress_keyed(
        &effect_request,
        Some(&seal.to_value()),
        &source,
        &bindings,
        at,
    )
    .map_err(io_error)?;
    let other_executor = PostgresWorker::new(
        &runtime2,
        &second_target,
        &active,
        &clock,
        &source,
        &bindings,
    )
    .map_err(io_error)?;
    let wire_seal = seal.to_value();
    assert_eq!(
        executor.execute(&effect_request, &json::Value::Null, None),
        Err(Refusal::IngressUnauthenticated)
    );
    let start = Barrier::new(2);
    let (first, second) = thread::scope(|threads| {
        let one = threads.spawn(|| {
            start.wait();
            executor.execute(&effect_request, &wire_seal, None)
        });
        start.wait();
        let two = other_executor.execute(&effect_request, &wire_seal, None);
        one.join().map(|one| (one, two))
    })
    .map_err(|_| fixture())?;
    let (first, second) = (first.map_err(io_error)?, second.map_err(io_error)?);
    assert_ne!(first.permit.is_some(), second.permit.is_some());
    let execution = if first.permit.is_some() {
        first
    } else {
        second
    };
    let issued = execution.permit.ok_or_else(fixture)?;
    // The fixture worker has no observer login. It retains charged dispatch after the actual target commits.
    assert!(
        matches!(execution.result, Err(Refusal::LedgerUnavailable(_))),
        "{:?}",
        execution.result
    );
    assert_eq!(
        Broker::with_permit_keys(&active, &clock, &ledger, &target, keyed)
            .present_permit(&issued, &effect_request),
        Refusal::PermitReplayed
    );
    transport::terminate("writ-disposable-effect-reader", 2)?;
    let evidence = target
        .evidence(issued.permit_id())
        .or_else(|_| target.evidence(issued.permit_id()))
        .map_err(io_error)?
        .ok_or_else(fixture)?;
    assert!(evidence.binds(
        "fixture-tenant",
        "quota-three",
        verified_effect.fingerprint().as_str()
    ));
    assert_eq!(evidence.result, writ_broker::effects::EffectResult::Applied);
    let observer = PostgresLedger::connect_tls(&coordinator_login, &ca, binding.clone(), 1)
        .map_err(io_error)?;
    let reconciling = Broker::with_permit_keys(&active, &clock, &observer, &target, keyed);
    reconciling.reconcile().map_err(io_error)?;
    let recovered = ledger
        .discover_execution("quota-three", verified_effect.fingerprint().as_str())
        .map_err(io_error)?
        .ok_or_else(fixture)?;
    assert_eq!(
        recovered.status,
        writ_broker::grants::ReceiptStatus::ObservedSuccess
    );
    assert_eq!(
        reserve(&effect_request)?,
        Ok(ReserveOutcome::Replayed(Replay::EffectCompleted))
    );
    // The custodian enters through the M3 broker, which verifies the human
    // operation, current protection classification and artifact bytes.
    use writ_broker::workflow::{SnapshotCheck, SnapshotStore, SourceUnavailable, WorkflowKey};
    struct Artifacts;
    impl SnapshotStore for Artifacts {
        fn check(
            &self,
            tenant: &str,
            project: &str,
            snapshot: &str,
            digest: &str,
        ) -> Result<SnapshotCheck, SourceUnavailable> {
            if (tenant, project) != ("fixture-tenant", "fixture-project")
                || !matches!(snapshot, "first" | "second")
            {
                return Ok(SnapshotCheck::Unknown);
            }
            Ok(
                if json::Digest::of_bytes(snapshot.as_bytes()).as_str() == digest {
                    SnapshotCheck::Matches
                } else {
                    SnapshotCheck::Differs
                },
            )
        }
    }
    let workflow = WorkflowKey {
        tenant_id: "fixture-tenant".into(),
        project_id: "fixture-project".into(),
        workflow_id: "delivery".into(),
    };
    let create = AdminRequest::CreateWorkflow {
        key: workflow.clone(),
        task_id: "delivery-task".into(),
        initial_state: "draft".into(),
        artifact_snapshot_id: "first".into(),
        artifact_digest: json::Digest::of_bytes(b"first").as_str().into(),
    };
    let admin = Broker::with_permit_keys(&active, &clock, &custodian, &target, keyed);
    admin
        .administer(&PolicyOperator, &presentation, &Artifacts, create)
        .map_err(io_error)?;
    admin
        .administer(
            &PolicyOperator,
            &presentation,
            &Artifacts,
            AdminRequest::UpdateArtifact {
                key: workflow,
                artifact_snapshot_id: "second".into(),
                artifact_digest: json::Digest::of_bytes(b"second").as_str().into(),
            },
        )
        .map_err(io_error)?;
    let mut declined = with_key("declined-target");
    let json::Value::Obj(fields) = &mut declined else {
        return Err(fixture());
    };
    fields.insert("expected_state_revision".into(), json::Value::Int(0));
    let Some(json::Value::Obj(action)) = fields.get_mut("action") else {
        return Err(fixture());
    };
    action.insert(
        "attributes".into(),
        json::obj([("workflow_id", json::s("delivery"))]),
    );
    let stale = Seal::create_keyed(&declined, adapter, &key, &material).ok_or_else(fixture)?;
    let refusal = executor
        .execute(&declined, &stale.to_value(), None)
        .map_err(io_error)?
        .result;
    assert_eq!(
        refusal.err().ok_or_else(fixture)?.code(),
        "STATE_REVISION_CONFLICT"
    );
    let json::Value::Obj(fields) = &mut declined else {
        return Err(fixture());
    };
    fields.insert("expected_state_revision".into(), json::Value::Int(1));
    let seal = Seal::create_keyed(&declined, adapter, &key, &material).ok_or_else(fixture)?;
    let failure = executor
        .execute(&declined, &seal.to_value(), None)
        .map_err(io_error)?;
    let failed = failure.permit.ok_or_else(fixture)?;
    assert_eq!(
        target
            .evidence(failed.permit_id())
            .map_err(io_error)?
            .ok_or_else(fixture)?
            .result,
        writ_broker::effects::EffectResult::Failed
    );
    reconciling.reconcile().map_err(io_error)?;
    assert_eq!(
        executor
            .execute(&declined, &seal.to_value(), None)
            .map_err(io_error)?
            .result,
        Ok(writ_broker::execute::Executed::Replayed(
            Replay::EffectFailed
        ))
    );
    // The same sealed broker path now crosses a scoped M4 ceremony before
    // reserving, dispatching to the independent target and reconciling.
    let authority_login: Config = std::env::var("WRIT_M10_TEST_POSTGRES_M4_DSN")
        .map_err(io_error)?
        .parse()
        .map_err(io_error)?;
    let authority = PostgresLedger::connect_tls(&authority_login, &ca, binding.clone(), 1)
        .map_err(io_error)?
        .with_m4_channel(
            m4_channel::test_channel().ok_or_else(fixture)?,
            FixedClock::new(at),
        );
    let actor = SubjectId::new("writ-local", "alice");
    use writ_broker::approval_store::{CeremonyResult, ReadTarget, RecordView};
    let login = |page| {
        authority
            .begin_read_session(&actor, page, "login")
            .map_err(io_error)?
            .map_err(|e| io_error(format!("{e:?}")))
    };
    let finish_login = |page, ch: &str, response: &[u8]| {
        authority
            .finish_read_session(&actor, page, ch, "login", response)
            .map_err(io_error)
    };
    let denied_login = login("wrong-page-test")?;
    assert!(finish_login("another-page", &denied_login.challenge_id, b"ok:cred-alice")?.is_err());
    assert!(finish_login(
        "wrong-page-test",
        &denied_login.challenge_id,
        b"ok:cred-alice"
    )?
    .is_err());
    let issued_login = login("page")?;
    let outcome = finish_login("page", &issued_login.challenge_id, b"ok:cred-alice")?
        .map_err(|e| io_error(format!("{e:?}")))?;
    let replay = finish_login("page", &issued_login.challenge_id, b"ok:cred-alice")?
        .map_err(|e| io_error(format!("{e:?}")))?;
    assert!(replay.replayed && !outcome.replayed);
    assert_eq!(outcome.ledger_seq, replay.ledger_seq);
    let CeremonyResult::ReadSessionOpened { session } = outcome.result else {
        return Err(fixture());
    };
    let approve = writ_broker::approval::ChallengeOperation::Approve;
    let local_revoker = SubjectId::new("writ-local", "project-revoker");
    let global_target = writ_broker::approval::RevocationTarget::Subject(actor.clone());
    assert_eq!(
        authority
            .begin_revocation(&local_revoker, &global_target, "scope check", "scope-check")
            .map_err(io_error)?
            .err(),
        Some(writ_broker::approval::ApprovalCode::PermissionMissing)
    );
    let revoke = |target: &writ_broker::approval::RevocationTarget| -> io::Result<()> {
        let reason = "scoped fixture withdrawal";
        let key = target.target_id();
        let issued = authority
            .begin_revocation(&actor, target, reason, &key)
            .map_err(io_error)?
            .map_err(|code| io_error(format!("{code:?}")))?;
        let finish = |reason, response: &[u8]| {
            authority
                .finish_revocation(target, reason, &issued.challenge_id, &key, response)
                .map_err(io_error)
        };
        assert_eq!(finish(reason, b"ok:cred-alice")?, Ok(()));
        if matches!(target, writ_broker::approval::RevocationTarget::Subject(_)) {
            assert!(finish(reason, b"ok:cred-alice")?.is_err());
        } else {
            assert_eq!(finish(reason, b"ok:cred-alice")?, Ok(()));
        }
        assert!(finish("changed reason", b"ok:cred-alice")?.is_err());
        assert!(finish(reason, b"wrong credential")?.is_err());
        Ok(())
    };
    for (id, action_digest) in [("m4-approved", "a"), ("m4-race", "b")] {
        let mut value = publish.clone();
        let json::Value::Obj(fields) = &mut value else {
            return Err(fixture());
        };
        fields.insert("idempotency_key".into(), json::s(id));
        let Some(json::Value::Obj(action)) = fields.get_mut("action") else {
            return Err(fixture());
        };
        action.insert(
            "action_digest".into(),
            json::s(&format!("sha256:{}", action_digest.repeat(64))),
        );
        if id == "m4-race" {
            action.insert(
                "attributes".into(),
                json::obj([("workflow_id", json::s("delivery"))]),
            );
        }
        let seal = Seal::create_keyed(&value, adapter, &key, &material).ok_or_else(fixture)?;
        let verified = verify_ingress_keyed(&value, Some(&seal.to_value()), &source, &bindings, at)
            .map_err(io_error)?;
        assert_eq!(
            executor
                .execute(&value, &seal.to_value(), None)
                .map_err(io_error)?
                .result,
            Err(Refusal::ApprovalRequired)
        );

        let observed = broker.observe().map_err(io_error)?;
        let hold = active.shared();
        let decision =
            writ_broker::authorize::authorize(&verified, &hold.trusted_inputs(revision), &observed)
                .map_err(io_error)?;
        let request = writ_broker::approval_store::approval_request_for(&decision, observed)
            .ok_or_else(fixture)?;
        assert_eq!(
            ledger.record_approval_request(&request).map_err(io_error)?,
            RequestRecorded::Exists(ApprovalStatus::Pending)
        );
        drop(hold);
        let read = authority
            .read_record(
                &session,
                &ReadTarget::ApprovalRequest {
                    request_id: request.request_id().to_string(),
                },
            )
            .map_err(io_error)?
            .map_err(|_| fixture())?;
        assert!(
            matches!(read,RecordView::ApprovalRequest{request:r,status:ApprovalStatus::Pending} if *r==request)
        );
        assert!(
            matches!(authority.read_record(&session,&ReadTarget::ApprovalInbox{after:String::new()}).map_err(io_error)?, Ok(RecordView::ApprovalInbox{requests,..}) if requests.contains(&request))
        );
        assert!(authority
            .read_record(
                &session,
                &ReadTarget::ApprovalRequest {
                    request_id: "absent".into()
                }
            )
            .map_err(io_error)?
            .is_err());
        let begin = |key| {
            authority
                .begin(&request, &actor, approve, key)
                .map_err(io_error)?
                .map_err(|code| io_error(format!("{code:?}")))
        };
        let finish = |challenge: &str, key: &str, response: &[u8]| {
            authority
                .finish(&request, approve, challenge, key, response)
                .map_err(io_error)
        };
        let refused = begin("refused-attempt")?;
        assert!(finish(&refused.challenge_id, "refused-attempt", b"wrong")?.is_err());
        assert!(finish(&refused.challenge_id, "refused-attempt", b"ok:cred-alice")?.is_err());
        let issued = begin(id)?;
        // Revoke cannot consume a purpose-bound approval challenge.
        assert!(authority
            .finish_revocation(
                &writ_broker::approval::RevocationTarget::Role("fixture-role".into()),
                "withdraw role",
                &issued.challenge_id,
                id,
                b"ok:cred-alice"
            )
            .map_err(io_error)?
            .is_err());
        let grant = finish(&issued.challenge_id, id, b"ok:cred-alice")?
            .map_err(|code| io_error(format!("{code:?}")))?
            .ok_or_else(fixture)?;
        assert_eq!(
            finish(&issued.challenge_id, id, b"ok:cred-alice")?,
            Ok(Some(grant.clone()))
        );
        assert!(finish(&issued.challenge_id, "different", b"ok:cred-alice")?.is_err());
        if id == "m4-race" {
            let script =
                std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("test_m4_use_order.py");
            let canonical = json::canonical(&value).map_err(|_| fixture())?;
            let check_order = |phase| -> io::Result<()> {
                let status = std::process::Command::new("python3")
                    .arg("-B")
                    .arg(&script)
                    .args([
                        phase,
                        grant.as_str(),
                        key.as_str(),
                        digest.as_str(),
                        &canonical,
                    ])
                    .status()?;
                assert!(status.success());
                Ok(())
            };
            check_order("before")?;
            let role = writ_broker::approval::RevocationTarget::Role("fixture-role".into());
            let reason = "fixture role withdrawal";
            let issued = authority
                .begin_revocation(&actor, &role, reason, "withdraw-role")
                .map_err(io_error)?
                .map_err(|code| io_error(format!("{code:?}")))?;
            for _ in 0..2 {
                assert_eq!(
                    authority
                        .finish_revocation(
                            &role,
                            reason,
                            &issued.challenge_id,
                            "withdraw-role",
                            b"ok:cred-alice"
                        )
                        .map_err(io_error)?,
                    Ok(())
                );
            }
            check_order("after")?;
            continue;
        }
        assert_eq!(
            broker.reserve(&verified, revision, Some(&grant)),
            Ok(ReserveOutcome::Reserved)
        );
        assert_eq!(
            broker2.reserve(&verified, revision, Some(&grant)),
            Ok(ReserveOutcome::Resumed)
        );
        let execution = executor
            .execute(&value, &seal.to_value(), Some(&grant))
            .map_err(io_error)?;
        let permit = execution
            .permit
            .ok_or_else(|| io_error(format!("{:?}", execution.result)))?;
        assert_eq!(
            target
                .evidence(permit.permit_id())
                .map_err(io_error)?
                .ok_or_else(fixture)?
                .result,
            writ_broker::effects::EffectResult::Applied
        );
        reconciling.reconcile().map_err(io_error)?;
        assert_eq!(
            broker.reserve(&verified, revision, Some(&grant)),
            Ok(ReserveOutcome::Replayed(Replay::EffectCompleted))
        );
        revoke(&writ_broker::approval::RevocationTarget::Grant(
            grant.as_str().into(),
        ))?;
        // A later withdrawal cannot undo the dispatched effect or its durable outcome.
        assert_eq!(
            broker.reserve(&verified, revision, Some(&grant)),
            Ok(ReserveOutcome::Replayed(Replay::EffectCompleted))
        );
    }
    revoke(&writ_broker::approval::RevocationTarget::Credential(
        "cred-spare".into(),
    ))?;
    revoke(&writ_broker::approval::RevocationTarget::Subject(
        actor.clone(),
    ))?;
    assert!(authority
        .read_record(
            &session,
            &ReadTarget::ApprovalInbox {
                after: String::new()
            }
        )
        .map_err(io_error)?
        .is_err());
    let offline = ActivePolicy::new(PolicyState::Absent);
    assert_eq!(
        custodian
            .publish_current_authorization(&offline.shared(), None, 1)
            .map_err(io_error)?,
        Some(2)
    );
    assert!(dispatch(&altered)?.is_err());
    assert!(matches!(
        reserve(&altered)?,
        Err(Refusal::LedgerUnavailable(_))
    ));
    assert_eq!(
        custodian
            .publish_current_authorization(&active.shared(), Some(selected.as_str()), 0)
            .map_err(io_error)?,
        None
    );
    assert_eq!(
        custodian
            .publish_current_authorization(&active.shared(), Some(selected.as_str()), 2)
            .map_err(io_error)?,
        Some(3)
    );
    assert_eq!(reserve(&altered)?, Ok(ReserveOutcome::Resumed));
    assert_eq!(
        acceptance_admin.activate_acceptance_policy(
            &PolicyOperator,
            &presentation,
            2,
            change(true)
        ),
        Ok(3)
    );
    assert_eq!(reserve(&altered)?, Err(Refusal::PromotionReceiptInvalid));
    ledger
        .revoke_key_material(
            &digest,
            KeyPurpose::Ingress,
            at,
            &OsActor { uid: 1234, pid: 7 },
            "end ingress",
        )
        .map_err(|_| fixture())?;
    assert_eq!(reserve(request)?, Err(Refusal::IngressUnauthenticated));
    Ok(())
}

#[test]
#[ignore = "requires the disposable PostgreSQL TLS integration fixture"]
fn configured_enterprise_review_binds_one_provider_session_and_live_enrollment() -> io::Result<()> {
    use writ_broker::grants::Verdict;
    use writ_ledger_postgres::enterprise::{EnterpriseChannel, EnterpriseMfa, EnterpriseVerifier};

    let fixture = || io::Error::other("enterprise identity fixture failed");
    // Storage/driver fixture only. The independent OIDC test covers the actual signature and TLS code exchange.
    struct FixtureProvider(i64);
    impl EnterpriseVerifier for FixtureProvider {
        type Pending = String;
        type Presentation = ();
        type Error = ();
        fn begin(&self, nonce: &str, _session: &[u8]) -> Result<(String, ()), ()> {
            Ok((nonce.to_owned(), ()))
        }
        fn finish(
            &self,
            nonce: &String,
            session: &[u8],
            reply: &[u8],
        ) -> Result<EnterpriseMfa, ()> {
            if session != b"browser" || reply != b"verified fixture callback" {
                return Err(());
            }
            Ok(EnterpriseMfa {
                subject: SubjectId::new("https://id.invalid", "approver"),
                audience: "enterprise-test".into(),
                credential: "device".into(),
                nonce: nonce.clone(),
                acr: "step-up".into(),
                amr: vec!["mfa".into()],
                authenticated: self.0,
                expires: self.0 + 60,
                token_digest: json::Digest::of_bytes(nonce.as_bytes()),
            })
        }
    }
    let (_, ca) = inputs()?;
    let connect = |name: &str| -> io::Result<_> {
        let config = std::env::var(name)
            .map_err(io_error)?
            .parse::<Config>()
            .map_err(io_error)?;
        PostgresLedger::connect_tls(&config, &ca, binding("identity-driver")?, 1).map_err(io_error)
    };
    let mut worker = connect("WRIT_M10_TEST_POSTGRES_WORKER_DSN")?;
    let registrar = connect("WRIT_M10_TEST_POSTGRES_TAKEOVER_DSN")?;
    let reader = connect("WRIT_M10_TEST_POSTGRES_OBSERVER_DSN")?;
    let at = Timestamp::parse_strict("2090-01-01T00:00:00Z").ok_or_else(fixture)?;
    worker.raise_time_floor(at).map_err(io_error)?;
    let request = ApprovalRequest::new(NewApprovalRequest {
        request_id: "driver-mfa".into(),
        tenant_id: "integration".into(),
        project_id: "identity-driver".into(),
        requester: SubjectId::new("ingress", "requester"),
        agent: None,
        action_kind: "fs.write".into(),
        canonical_resource_id: "file:integration/identity-driver/root/sample".into(),
        action_digest: "action".into(),
        action: json::obj([("kind", json::s("fs.write"))]),
        capabilities: vec![],
        policy_bundle_sha: "policy".into(),
        request_fingerprint: "fingerprint".into(),
        created_at: at,
        expires_at: at.plus_seconds(90),
        required_approvers: 1,
    })
    .map_err(|_| fixture())?;
    worker.record_approval_request(&request).map_err(io_error)?;
    let subject = SubjectId::new("https://id.invalid", "approver");
    assert!(registrar
        .enroll_enterprise_approver(FIRST, &subject, "device", &[])
        .map_err(io_error)?);
    let provider = FixtureProvider(at.unix_seconds());
    let channel = EnterpriseChannel::new(&reader, &provider);
    let (review, ()) = channel
        .begin(&request, SECOND, FIRST, Verdict::Denied, b"browser")
        .map_err(|_| fixture())?;
    assert!(review
        .verify(b"foreign", b"verified fixture callback")
        .is_err());
    assert!(review.verify(b"browser", b"unverified").is_err());
    let proof = review
        .verify(b"browser", b"verified fixture callback")
        .map_err(|_| fixture())?;
    assert!(proof.record().map_err(io_error)?);
    assert!(proof.record().map_err(io_error)?);
    assert!(registrar
        .revoke_enterprise_approver(FIRST, &subject, "device")
        .map_err(io_error)?);
    assert!(!proof.record().map_err(io_error)?);
    Ok(())
}
