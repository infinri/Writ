use std::{
    io::{Read, Write},
    os::unix::net::UnixListener,
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering},
    thread,
    time::Duration,
};

use rusqlite::Connection;
use writ_managed_model::{
    meter::read_charge,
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
    let zero = restarted
        .reply(br#"{"version":1,"request_id":"request","provider_id":"provider","attempt":2}"#)
        .unwrap()
        .unwrap();
    assert_eq!(read_charge(zero.as_bytes(), next), Ok(Usage::default()));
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
        let (mut peer, _) = listener.accept().unwrap();
        let mut request = Vec::new();
        peer.read_to_end(&mut request).unwrap();
        let reply = store.reply(&request).unwrap().unwrap();
        peer.write_all(reply.as_bytes()).unwrap();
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
