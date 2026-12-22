use std::{
    io::{self, Write},
    net::Shutdown,
    os::unix::{
        fs::MetadataExt,
        net::{UnixListener, UnixStream},
    },
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering},
    thread,
    time::Duration,
};

use rusqlite::Connection;
use writ_model_contract::Capability;

use super::reservation_store::{
    ChargeRecovery, RecoveryPage, RecoveryStatus, Reservation, ReservationStore,
};
use writ_managed_model::{
    meter::{final_charge, read_charge, submit_bound_meter_charge, submit_meter_charge},
    stream::{TransportAttempt, Usage},
    Config,
};

use super::meter_store::{Recorded, Store, StoreError};

const ATTEMPT: TransportAttempt<'static> = TransportAttempt {
    request_id: "request",
    provider_id: "provider",
    sequence: 1,
};
const CHARGE: Usage = Usage {
    input_tokens: 20,
    output_tokens: 10,
};
const REQUEST: &[u8] =
    br#"{"version":1,"request_id":"request","provider_id":"provider","attempt":1}"#;
const NEXT_REQUEST: &[u8] =
    br#"{"version":1,"request_id":"request","provider_id":"provider","attempt":2}"#;

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let directory = std::env::temp_dir().join(format!(
            "writ-meter-store-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir(&directory).unwrap();
        Self(directory)
    }

    fn store(&self) -> Store {
        Store::attach(Connection::open(self.0.join("meter.sqlite")).unwrap()).unwrap()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        std::fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn committed_final_charges_are_exact_idempotent_and_durable() {
    let fixture = Fixture::new();
    let mut writer = fixture.store();
    assert_eq!(writer.reply(REQUEST).unwrap(), None);
    assert_eq!(
        writer.record_final(ATTEMPT, CHARGE).unwrap(),
        Recorded::Committed
    );
    drop(writer);

    let mut restarted = fixture.store();
    assert_eq!(
        restarted.record_final(ATTEMPT, CHARGE).unwrap(),
        Recorded::AlreadyRecorded
    );
    assert!(matches!(
        restarted.record_final(ATTEMPT, Usage::default()),
        Err(StoreError::Conflict)
    ));
    let reply = restarted.reply(REQUEST).unwrap().unwrap();
    assert_eq!(read_charge(reply.as_bytes(), ATTEMPT), Ok(CHARGE));
    for key in [
        br#"{"version":1,"request_id":"another","provider_id":"provider","attempt":1}"#.as_slice(),
        br#"{"version":1,"request_id":"request","provider_id":"another","attempt":1}"#,
        br#"{"version":1,"request_id":"request","provider_id":"provider","attempt":2}"#,
    ] {
        assert_eq!(restarted.reply(key).unwrap(), None);
    }
    let next = TransportAttempt {
        sequence: 2,
        ..ATTEMPT
    };
    assert_eq!(
        restarted.record_final(next, Usage::default()).unwrap(),
        Recorded::Committed
    );
    let zero = restarted.reply(NEXT_REQUEST).unwrap().unwrap();
    assert_eq!(read_charge(zero.as_bytes(), next), Ok(Usage::default()));
}

#[test]
fn commits_or_rejects_the_entire_measurement_batch_and_recovers_exact_retries() {
    let fixture = Fixture::new();
    let mut writer = fixture.store();
    writer.record_final(ATTEMPT, CHARGE).unwrap();
    let next = TransportAttempt {
        sequence: 2,
        ..ATTEMPT
    };
    let invalid = TransportAttempt {
        sequence: 0,
        ..ATTEMPT
    };
    assert!(matches!(
        writer.record_final_batch(&[(next, CHARGE), (invalid, CHARGE)]),
        Err(StoreError::Protocol(_))
    ));
    assert!(matches!(
        writer.record_final_batch(&[(next, CHARGE), (ATTEMPT, Usage::default())]),
        Err(StoreError::Conflict)
    ));
    assert!(matches!(
        writer.record_final_batch(&[(next, CHARGE), (next, Usage::default())]),
        Err(StoreError::Conflict)
    ));
    assert!(matches!(
        writer.record_final_batch(&[(next, CHARGE); 129]),
        Err(StoreError::BatchTooLarge)
    ));
    assert_eq!(writer.reply(NEXT_REQUEST).unwrap(), None);

    let measurements = [(ATTEMPT, CHARGE), (next, Usage::default())];
    assert_eq!(
        writer.record_final_batch(&measurements).unwrap(),
        vec![Recorded::AlreadyRecorded, Recorded::Committed]
    );
    drop(writer);

    let mut restarted = fixture.store();
    assert_eq!(
        restarted.record_final_batch(&measurements).unwrap(),
        vec![Recorded::AlreadyRecorded, Recorded::AlreadyRecorded]
    );
    let zero = restarted.reply(NEXT_REQUEST).unwrap().unwrap();
    assert_eq!(read_charge(zero.as_bytes(), next), Ok(Usage::default()));
}

#[test]
fn detects_a_later_write_changing_an_earlier_batch_charge() {
    let fixture = Fixture::new();
    let mut writer = fixture.store();
    Connection::open(fixture.0.join("meter.sqlite"))
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER modify_first_charge AFTER INSERT ON writ_meter_final_v1
             WHEN NEW.attempt = 2
             BEGIN UPDATE writ_meter_final_v1 SET reply='{}' WHERE attempt=1; END;",
        )
        .unwrap();
    let next = TransportAttempt {
        sequence: 2,
        ..ATTEMPT
    };
    assert!(matches!(
        writer.record_final_batch(&[(ATTEMPT, CHARGE), (next, Usage::default())]),
        Err(StoreError::WriteNotRetained)
    ));
    assert_eq!(writer.reply(REQUEST).unwrap(), None);
    assert_eq!(writer.reply(NEXT_REQUEST).unwrap(), None);
}

#[test]
fn refuses_incomplete_queries_and_corrupt_stored_responses() {
    assert!(matches!(
        Store::attach(Connection::open_in_memory().unwrap()),
        Err(StoreError::Durability)
    ));
    let fixture = Fixture::new();
    let mut store = fixture.store();
    assert!(matches!(
        store.reply(br#"{"version":1,"request_id":"request","provider_id":"provider","attempt":1,"input_tokens":20}"#),
        Err(StoreError::Protocol(_))
    ));
    for attempt in [
        TransportAttempt {
            sequence: 0,
            ..ATTEMPT
        },
        TransportAttempt {
            provider_id: "bad/path",
            ..ATTEMPT
        },
    ] {
        assert!(matches!(
            store.record_final(attempt, CHARGE),
            Err(StoreError::Protocol(_))
        ));
    }
    assert!(matches!(
        store.record_final(
            ATTEMPT,
            Usage {
                input_tokens: u64::MAX,
                ..CHARGE
            }
        ),
        Err(StoreError::Protocol(_))
    ));
    store.record_final(ATTEMPT, CHARGE).unwrap();
    Connection::open(fixture.0.join("meter.sqlite"))
        .unwrap()
        .execute("UPDATE writ_meter_final_v1 SET reply='{}'", [])
        .unwrap();
    assert!(matches!(store.reply(REQUEST), Err(StoreError::Protocol(_))));
}

#[test]
fn restarted_store_answers_the_existing_authenticated_client() {
    let fixture = Fixture::new();
    fixture.store().record_final(ATTEMPT, CHARGE).unwrap();
    let socket_path = fixture.0.join("meter.sock");
    let listener = UnixListener::bind(&socket_path).unwrap();
    let uid = std::fs::metadata(&socket_path)
        .map(|metadata| std::os::unix::fs::MetadataExt::uid(&metadata))
        .unwrap();
    let settings = format!(
        r#"{{"version":1,"providers":[],"policies":[],
        "meter":{{"socket":"{}","peer_uid":{uid}}}}}"#,
        socket_path.display()
    );
    let store = fixture.store();
    let server = thread::spawn(move || {
        let (peer, _) = listener.accept().unwrap();
        store.serve(peer, uid, Duration::from_secs(2)).unwrap();
    });
    assert_eq!(
        Config::load(settings.as_bytes())
            .unwrap()
            .reconcile_charge(ATTEMPT, Duration::from_secs(2))
            .unwrap(),
        CHARGE
    );
    server.join().unwrap();
}

#[test]
fn bound_meter_ingest_refuses_wrong_namespace_before_persistence() {
    let fixture = Fixture::new();
    let path = fixture.0.join("bound-meter.sqlite");
    let mut meter =
        Store::attach_for_namespace(Connection::open(&path).unwrap(), "expected").unwrap();
    let uid = std::fs::metadata(&fixture.0).unwrap().uid();
    let timeout = Duration::from_secs(2);
    for (namespace, accepted) in [("wrong", false), ("expected", true), ("expected", true)] {
        let (producer, receiver) = UnixStream::pair().unwrap();
        let sender = thread::spawn(move || {
            submit_bound_meter_charge(producer, uid, timeout, ATTEMPT, CHARGE, namespace)
        });
        assert_eq!(meter.serve_ingest(receiver, uid, timeout).is_ok(), accepted);
        assert_eq!(sender.join().unwrap().is_ok(), accepted);
        assert_eq!(
            meter.reply(REQUEST).unwrap(),
            accepted.then(|| final_charge(ATTEMPT, CHARGE).unwrap()),
        );
    }
    drop(meter);
    let legacy = fixture.store();
    assert!(matches!(
        Store::attach_for_namespace(
            Connection::open(fixture.0.join("meter.sqlite")).unwrap(),
            "expected",
        ),
        Err(StoreError::MeterBinding)
    ));
    assert_eq!(legacy.reply(REQUEST).unwrap(), None);
}

#[test]
fn authenticated_producer_ingest_replays_a_lost_acknowledgment_after_restart() {
    let fixture = Fixture::new();
    let uid = std::fs::metadata(&fixture.0).unwrap().uid();
    let timeout = Duration::from_secs(2);
    let mut store = fixture.store();
    let (mut producer, meter) = UnixStream::pair().unwrap();
    writeln!(producer, "{}", final_charge(ATTEMPT, CHARGE).unwrap()).unwrap();
    producer.shutdown(Shutdown::Both).unwrap();
    assert_eq!(
        store.serve_ingest(meter, uid, timeout).unwrap_err().kind(),
        io::ErrorKind::BrokenPipe
    );
    drop(store);

    let mut restarted = fixture.store();
    let (producer, meter) = UnixStream::pair().unwrap();
    let same = thread::spawn(move || submit_meter_charge(producer, uid, timeout, ATTEMPT, CHARGE));
    restarted.serve_ingest(meter, uid, timeout).unwrap();
    same.join().unwrap().unwrap();

    let (producer, meter) = UnixStream::pair().unwrap();
    let conflicting = thread::spawn(move || {
        submit_meter_charge(producer, uid, timeout, ATTEMPT, Usage::default())
    });
    assert_eq!(
        restarted
            .serve_ingest(meter, uid, timeout)
            .unwrap_err()
            .kind(),
        io::ErrorKind::AlreadyExists
    );
    assert_eq!(
        conflicting.join().unwrap().unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    let reply = restarted.reply(REQUEST).unwrap().unwrap();
    assert_eq!(read_charge(reply.as_bytes(), ATTEMPT), Ok(CHARGE));
}

#[test]
fn meter_ingest_requires_its_own_authenticated_peer_and_exact_frame() {
    let fixture = Fixture::new();
    let uid = std::fs::metadata(&fixture.0).unwrap().uid();
    let timeout = Duration::from_secs(2);
    let mut store = fixture.store();
    let charge = final_charge(ATTEMPT, CHARGE).unwrap();
    for (peer_uid, request, expected) in [
        (
            uid.wrapping_add(1),
            format!("{charge}\n"),
            io::ErrorKind::PermissionDenied,
        ),
        (uid, format!("{charge}\n{{}}\n"), io::ErrorKind::InvalidData),
        (uid, charge.clone(), io::ErrorKind::InvalidData),
    ] {
        let (mut producer, meter) = UnixStream::pair().unwrap();
        producer.write_all(request.as_bytes()).unwrap();
        producer.shutdown(Shutdown::Write).unwrap();
        assert_eq!(
            store
                .serve_ingest(meter, peer_uid, timeout)
                .unwrap_err()
                .kind(),
            expected
        );
    }
    let (producer, meter) = UnixStream::pair().unwrap();
    let receipt =
        thread::spawn(move || submit_meter_charge(producer, uid, timeout, ATTEMPT, CHARGE));
    assert_eq!(
        store.serve(meter, uid, timeout).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    assert_eq!(
        receipt.join().unwrap().unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    assert_eq!(store.reply(REQUEST).unwrap(), None);
}

#[test]
fn verifies_the_retained_charge_before_committing() {
    let fixture = Fixture::new();
    let mut store = fixture.store();
    let database = Connection::open(fixture.0.join("meter.sqlite")).unwrap();
    for statement in [
        "UPDATE writ_meter_final_v1 SET reply='{}'",
        "DELETE FROM writ_meter_final_v1",
    ] {
        database
            .execute_batch(&format!(
                "CREATE TRIGGER modify_charge AFTER INSERT ON writ_meter_final_v1
                 BEGIN {statement}; END;"
            ))
            .unwrap();
        assert!(matches!(
            store.record_final(ATTEMPT, CHARGE),
            Err(StoreError::WriteNotRetained)
        ));
        assert_eq!(store.reply(REQUEST).unwrap(), None);
        database
            .execute_batch("DROP TRIGGER modify_charge")
            .unwrap();
    }
    assert_eq!(
        store.record_final(ATTEMPT, CHARGE).unwrap(),
        Recorded::Committed
    );
}

#[test]
fn requesting_store_reserves_before_transport_and_recovers_without_dispatch() {
    use std::io;
    use writ_managed_model::stream::{Failure, Limits, MeteredFailure, Stream};

    let fixture = Fixture::new();
    let path = fixture.0.join("requesting.sqlite");
    let mut store = ReservationStore::attach(Connection::open(&path).unwrap()).unwrap();
    let limits = Limits {
        bytes: 200,
        events: 4,
        input_tokens: 20,
        output_tokens: 10,
    };
    let stream = || Stream::new(ATTEMPT.request_id, Capability::Text, limits);
    {
        let mut budget = store.begin(ATTEMPT.request_id, CHARGE).unwrap();
        let result = stream().consume_metered_ndjson(
            &mut budget,
            ATTEMPT.provider_id,
            |attempt, limit| {
                let reader = ReservationStore::attach(Connection::open(&path).unwrap()).unwrap();
                assert_eq!(attempt, ATTEMPT);
                assert_eq!(
                    reader.reservations(attempt.request_id).unwrap(),
                    vec![Reservation {
                        provider_id: attempt.provider_id.into(),
                        sequence: attempt.sequence,
                        limit,
                        measured: None,
                    }]
                );
                Err::<io::Cursor<Vec<u8>>, _>(io::ErrorKind::BrokenPipe.into())
            },
            || false,
            |_| None,
        );
        assert_eq!(result, Err(MeteredFailure::MeasurementUnavailable));
        assert_eq!(budget.remaining(), Usage::default());
        assert_eq!(
            stream().consume_metered_ndjson(
                &mut budget,
                ATTEMPT.provider_id,
                |_, _| -> io::Result<io::Cursor<Vec<u8>>> { panic!("already charged") },
                || false,
                |_| None,
            ),
            Err(MeteredFailure::InsufficientAllowance)
        );
    }
    drop(store);

    let mut reopened = ReservationStore::attach(Connection::open(&path).unwrap()).unwrap();
    assert!(matches!(
        reopened.begin(ATTEMPT.request_id, CHARGE),
        Err(StoreError::Conflict)
    ));
    let other_provider = TransportAttempt {
        provider_id: "other",
        ..ATTEMPT
    };
    assert!(matches!(
        reopened.reconcile(other_provider, CHARGE),
        Err(StoreError::Conflict)
    ));
    for _ in 0..2 {
        reopened.reconcile(ATTEMPT, Usage::default()).unwrap();
    }
    assert!(matches!(
        reopened.reconcile(ATTEMPT, CHARGE),
        Err(StoreError::Conflict)
    ));
    assert_eq!(
        reopened.reservations(ATTEMPT.request_id).unwrap()[0].measured,
        Some(Usage::default())
    );

    let mut other = reopened.begin("cancelled", CHARGE).unwrap();
    assert_eq!(
        Stream::new("cancelled", Capability::Text, limits).consume_metered_ndjson(
            &mut other,
            ATTEMPT.provider_id,
            |_, _| -> io::Result<io::Cursor<Vec<u8>>> { panic!("cancelled") },
            || true,
            |_| None,
        ),
        Err(MeteredFailure::Stream(Failure::Cancelled))
    );
}

#[test]
fn restart_reconciles_bounded_pending_attempts_and_preserves_missing_readings() {
    use writ_managed_model::stream::{Limits, MeteredFailure, Stream};

    let fixture = Fixture::new();
    let path = fixture.0.join("requesting.sqlite");
    let mut requester = ReservationStore::attach(Connection::open(&path).unwrap()).unwrap();
    let socket = fixture.0.join("recovery.sock");
    let listener = UnixListener::bind(&socket).unwrap();
    let uid = std::fs::metadata(&socket).unwrap().uid();
    let config = Config::load(
        format!(
            r#"{{"version":2,"providers":[],"policies":[],
                 "meter":{{"socket":"{}","peer_uid":{uid},"namespace":"original-ledger"}}}}"#,
            socket.display()
        )
        .as_bytes(),
    )
    .unwrap();
    let alternate = Config::load(
        format!(
            r#"{{"version":2,"providers":[],"policies":[],
                 "meter":{{"socket":"{}","peer_uid":{uid},"namespace":"different-ledger"}}}}"#,
            socket.display()
        )
        .as_bytes(),
    )
    .unwrap();
    let provider_id = "second";
    let second = TransportAttempt {
        provider_id,
        sequence: 2,
        ..ATTEMPT
    };
    {
        let mut budget = requester
            .begin_for_meter(
                &config,
                ATTEMPT.request_id,
                Usage {
                    input_tokens: 40,
                    output_tokens: 20,
                },
            )
            .unwrap();
        let limits = Limits {
            bytes: 200,
            events: 4,
            input_tokens: CHARGE.input_tokens,
            output_tokens: CHARGE.output_tokens,
        };
        for provider_id in [ATTEMPT.provider_id, provider_id] {
            assert_eq!(
                Stream::new(ATTEMPT.request_id, Capability::Text, limits).consume_metered_ndjson(
                    &mut budget,
                    provider_id,
                    |_, _| Err::<io::Cursor<Vec<u8>>, _>(io::ErrorKind::BrokenPipe.into()),
                    || false,
                    |_| None,
                ),
                Err(MeteredFailure::MeasurementUnavailable)
            );
        }
    }
    drop(requester);
    let mut requester = ReservationStore::attach(Connection::open(path).unwrap()).unwrap();

    requester.begin("legacy-request", CHARGE).unwrap();
    assert_eq!(
        requester.pending_requests(&config, None, 1).unwrap(),
        [ATTEMPT.request_id]
    );
    assert!(requester
        .pending_requests(&alternate, None, 1)
        .unwrap()
        .is_empty());
    assert!(requester
        .pending_requests(&config, Some(ATTEMPT.request_id), 1)
        .unwrap()
        .is_empty());
    assert!(matches!(
        requester.pending_requests(&config, None, 0),
        Err(StoreError::InvalidRecoveryLimit)
    ));
    let timeout = Duration::from_secs(2);
    assert!(matches!(
        requester.recover_pending(&alternate, ATTEMPT.request_id, 0, 1, timeout),
        Err(StoreError::MeterBinding)
    ));
    assert!(matches!(
        requester.recover_pending(&config, "legacy-request", 0, 1, timeout),
        Err(StoreError::MeterBinding)
    ));
    listener.set_nonblocking(true).unwrap();
    assert_eq!(
        listener.accept().unwrap_err().kind(),
        io::ErrorKind::WouldBlock
    );
    listener.set_nonblocking(false).unwrap();

    let path = fixture.0.join("meter.sqlite");
    let mut meter =
        Store::attach_for_namespace(Connection::open(&path).unwrap(), "original-ledger").unwrap();
    assert!(matches!(
        Store::attach_for_namespace(Connection::open(&path).unwrap(), "different-ledger"),
        Err(StoreError::MeterBinding)
    ));
    assert!(matches!(
        Store::attach(Connection::open(&path).unwrap()),
        Err(StoreError::MeterBinding)
    ));
    meter.record_final(second, CHARGE).unwrap();
    drop(meter);
    let mut meter =
        Store::attach_for_namespace(Connection::open(&path).unwrap(), "original-ledger").unwrap();
    let wrong_meter = Store::attach_for_namespace(
        Connection::open(fixture.0.join("wrong-meter.sqlite")).unwrap(),
        "different-ledger",
    )
    .unwrap();
    let server = thread::spawn(move || {
        let error = wrong_meter
            .serve(listener.accept().unwrap().0, uid, timeout)
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        for _ in 0..2 {
            meter
                .serve(listener.accept().unwrap().0, uid, timeout)
                .unwrap();
        }
        meter.record_final(ATTEMPT, Usage::default()).unwrap();
        meter
            .serve(listener.accept().unwrap().0, uid, timeout)
            .unwrap();
    });

    assert!(matches!(
        requester.recover_pending(&config, ATTEMPT.request_id, 0, 0, timeout),
        Err(StoreError::InvalidRecoveryLimit)
    ));
    let wrong = requester
        .recover_pending(&config, ATTEMPT.request_id, 0, 1, timeout)
        .unwrap();
    assert_eq!(
        wrong.attempts[0].status,
        RecoveryStatus::Unverified(io::ErrorKind::InvalidData)
    );
    let first = requester
        .recover_pending(&config, ATTEMPT.request_id, 0, 1, timeout)
        .unwrap();
    assert_eq!(
        first,
        RecoveryPage {
            attempts: vec![ChargeRecovery {
                provider_id: ATTEMPT.provider_id.into(),
                sequence: 1,
                status: RecoveryStatus::NoReading,
            }],
            more: true,
        }
    );
    let next = requester
        .recover_pending(&config, ATTEMPT.request_id, 1, 1, timeout)
        .unwrap();
    assert_eq!(
        next,
        RecoveryPage {
            attempts: vec![ChargeRecovery {
                provider_id: provider_id.into(),
                sequence: 2,
                status: RecoveryStatus::Recorded(CHARGE),
            }],
            more: false,
        }
    );
    let retry = requester
        .recover_pending(&config, ATTEMPT.request_id, 0, 1, timeout)
        .unwrap();
    assert_eq!(
        retry.attempts[0].status,
        RecoveryStatus::Recorded(Usage::default())
    );
    assert!(!retry.more);
    assert!(requester
        .pending_requests(&config, None, 1)
        .unwrap()
        .is_empty());
    server.join().unwrap();
    let recovered = requester.reservations(ATTEMPT.request_id).unwrap();
    assert_eq!(recovered[0].measured, Some(Usage::default()));
    assert_eq!(recovered[1].measured, Some(CHARGE));
    assert_eq!(
        requester
            .recover_pending(&config, ATTEMPT.request_id, 0, 1, timeout)
            .unwrap(),
        RecoveryPage {
            attempts: Vec::new(),
            more: false,
        }
    );
    assert!(matches!(
        requester.recover_pending(&config, "unclaimed-request", 0, 1, timeout),
        Err(StoreError::Conflict)
    ));
    assert!(matches!(
        requester.begin(ATTEMPT.request_id, CHARGE),
        Err(StoreError::Conflict)
    ));
}

#[test]
fn requesting_store_failure_prevents_transport_and_meter_io() {
    use std::io;
    use writ_managed_model::stream::{Limits, MeteredFailure, Stream};

    let fixture = Fixture::new();
    let path = fixture.0.join("requesting.sqlite");
    let mut store = ReservationStore::attach(Connection::open(&path).unwrap()).unwrap();
    Connection::open(&path)
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER refuse_reservation BEFORE INSERT ON writ_request_reservation_v1
             BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END;",
        )
        .unwrap();
    let mut budget = store.begin(ATTEMPT.request_id, CHARGE).unwrap();
    let result = Stream::new(
        ATTEMPT.request_id,
        Capability::Text,
        Limits {
            bytes: 200,
            events: 4,
            input_tokens: 20,
            output_tokens: 10,
        },
    )
    .consume_metered_ndjson(
        &mut budget,
        ATTEMPT.provider_id,
        |_, _| -> io::Result<io::Cursor<Vec<u8>>> { panic!("uncommitted reservation") },
        || false,
        |_| panic!("no transport attempt"),
    );
    assert_eq!(result, Err(MeteredFailure::AccountingUnavailable));
}

#[test]
fn persistence_failure_during_finalization_stops_allowance_reuse() {
    use std::io;
    use writ_managed_model::stream::{Limits, MeterReading, MeteredFailure, Stream};

    let fixture = Fixture::new();
    let path = fixture.0.join("requesting.sqlite");
    let mut store = ReservationStore::attach(Connection::open(&path).unwrap()).unwrap();
    let interfering_connection = Connection::open(&path).unwrap();
    interfering_connection
        .execute_batch(
            "CREATE TRIGGER refuse_final BEFORE UPDATE OF charge ON writ_request_reservation_v1
             BEGIN SELECT RAISE(IGNORE); END;",
        )
        .unwrap();
    {
        let mut budget = store.begin(ATTEMPT.request_id, CHARGE).unwrap();
        let result = Stream::new(
            ATTEMPT.request_id,
            Capability::Text,
            Limits {
                bytes: 200,
                events: 4,
                input_tokens: 20,
                output_tokens: 10,
            },
        )
        .consume_metered_ndjson(
            &mut budget,
            ATTEMPT.provider_id,
            |_, _| Err::<io::Cursor<Vec<u8>>, _>(io::ErrorKind::BrokenPipe.into()),
            || false,
            |attempt| {
                Some(MeterReading {
                    attempt,
                    usage: Usage::default(),
                })
            },
        );
        assert_eq!(result, Err(MeteredFailure::AccountingUnavailable));
        assert_eq!(budget.remaining(), Usage::default());
    }
    assert_eq!(
        store.reservations(ATTEMPT.request_id).unwrap()[0].measured,
        None
    );
    interfering_connection
        .execute_batch("DROP TRIGGER refuse_final;")
        .unwrap();
    store.reconcile(ATTEMPT, Usage::default()).unwrap();
}
