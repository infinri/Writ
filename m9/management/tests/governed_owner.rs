#![allow(clippy::unwrap_used)]
mod common;
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    path::Path,
    process::{Command, Stdio},
};
use writ_broker::clock::{ClockError, TrustedClock};
use writ_kernel::{
    json::{self, Digest, Value},
    time::Timestamp,
};
use writ_local_management::governed_owner::Owner;
use writ_policy_management_lab::{
    identity::{CatalogAuthority, CATALOG_SCHEMA},
    Store,
};
use writ_policy_publication_lab::{
    Approval, CurrentTrust, Error, Intent, Registry, Scope, TrustAuthority, VerificationKey,
    VerificationSource,
};

struct Unprovisioned;
impl TrustAuthority for Unprovisioned {
    fn current(&self) -> Result<impl CurrentTrust + '_, Error> {
        Ok(self)
    }
}
impl VerificationSource for &Unprovisioned {
    fn resolve(&self, _: &str) -> Result<VerificationKey, Error> {
        Err(Error::Trust)
    }
}
impl TrustedClock for &Unprovisioned {
    fn now(&self) -> Result<Timestamp, ClockError> {
        Err(ClockError::Source)
    }
}
impl CurrentTrust for &Unprovisioned {
    fn approve(&self, _: &Intent, _: &[u8], _: Timestamp) -> Result<Approval, Error> {
        Err(Error::Authority)
    }
}

fn accept(listener: &std::os::unix::net::UnixListener) -> std::os::unix::net::UnixStream {
    use std::time::{Duration, Instant};
    listener.set_nonblocking(true).unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        match listener.accept() {
            Ok((stream, _)) => {
                stream.set_nonblocking(true).unwrap();
                return stream;
            }
            Err(error)
                if error.kind() == std::io::ErrorKind::WouldBlock && Instant::now() < deadline =>
            {
                std::thread::sleep(Duration::from_millis(10))
            }
            Err(error) => panic!("no accepted management peer: {error}"),
        }
    }
}

#[test]
fn installed_policy_reader_uses_live_owner_and_stopped_registry() {
    let root = std::env::temp_dir().join(format!("writ-gov-policy-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let secret = root.join("credential");
    let token = b"a-scoped-management-credential-for-policy";
    common::credential(&secret, token).unwrap();
    let identity = CatalogAuthority(root.join("identity.sqlite"));
    let db = rusqlite::Connection::open(&identity.0).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    db.execute_batch("INSERT INTO principals VALUES ('reader','management',1); INSERT INTO scoped_grants VALUES ('reader','tenant','project','viewer')").unwrap();
    db.execute(
        "INSERT INTO credentials VALUES (?,'reader',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();
    let drafts = root.join("drafts.sqlite");
    let store = Store::create(&drafts).unwrap();
    let path = root.join("registry.sqlite");
    let registry = Registry::create(
        &path,
        Scope::new("tenant", "project").unwrap(),
        Unprovisioned,
    )
    .unwrap();
    let socket = root.join("p.sock");
    let listener = std::os::unix::net::UnixListener::bind(&socket).unwrap();
    fs::set_permissions(&socket, fs::Permissions::from_mode(0o600)).unwrap();
    let uid = rustix::process::geteuid().as_raw();
    let trust = root.join("trust.json");
    let raw=br#"{"version":"writ-policy-inspection-trust/1","scope":{"tenant":"tenant","project":"project"},"keys":[]}"#;
    fs::write(&trust, raw).unwrap();
    let invoke = |project: &str, socket: Option<&Path>, pin: &str| {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"));
        cmd.arg("policy")
            .arg(&drafts)
            .arg(&secret)
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity.0)
            .env("WRIT_POLICY_PUBLICATION_DB", &path)
            .env("WRIT_POLICY_INSPECTION_TRUST", &trust)
            .env("WRIT_POLICY_INSPECTION_TRUST_DIGEST", pin)
            .env_remove("WRIT_POLICY_OWNER_SOCKET");
        if let Some(channel) = socket {
            cmd.env("WRIT_POLICY_OWNER_SOCKET", channel)
                .env("WRIT_POLICY_OWNER_UID", uid.to_string());
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        write!(child.stdin.take().unwrap(),r#"{{"version":"/manage/v1","scope":{{"tenant":"tenant","project":"{project}"}},"operation":"publication_history","after":0,"limit":5}}"#).unwrap();
        let out = child.wait_with_output().unwrap();
        json::parse(&out.stdout).unwrap()
    };
    std::thread::scope(|threads| {
        let reading = threads.spawn(|| invoke("project", Some(&socket), "unused"));
        let stream = accept(&listener);
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_io()
            .build()
            .unwrap();
        let _guard = rt.enter();
        let peer = tokio::net::UnixStream::from_std(stream).unwrap();
        Owner::Publication {
            registry: &registry,
            captures: None,
        }
        .serve_connection(peer, uid, &identity, &store)
        .unwrap();
        assert_eq!(
            reading.join().unwrap().get("result").unwrap().get("events"),
            Some(&Value::Arr(vec![]))
        );
    });
    drop(registry);
    let pin = Digest::of_bytes(raw);
    assert_eq!(
        invoke("project", None, pin.as_str()).get("ok"),
        Some(&Value::Bool(true))
    );
    assert_eq!(
        invoke("other", None, pin.as_str()).get("ok"),
        Some(&Value::Bool(false))
    );
    assert_eq!(
        invoke("project", None, "wrong").get("ok"),
        Some(&Value::Bool(false))
    );
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn installed_waiver_request_refuses_unsealed_transition_at_live_owner() {
    use writ_broker::{
        clock::FixedClock,
        execute::{Broker, PermitKeys},
        ingress::IngressBindings,
        keys::MemoryKeySource,
        policy::{ActivePolicy, PolicyState},
    };
    use writ_ledger_sqlite::{SqliteEffectStore, SqliteLedger};
    use writ_policy_management_lab::managed_waiver::KeyedWaiverTransitions;
    let root = std::env::temp_dir().join(format!("writ-gov-waiver-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let token = b"an-authenticated-waiver-operator-credential";
    let secret = root.join("credential");
    common::credential(&secret, token).unwrap();
    let identity = CatalogAuthority(root.join("identity.sqlite"));
    let db = rusqlite::Connection::open(&identity.0).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    db.execute_batch("INSERT INTO principals VALUES ('operator','management',1); INSERT INTO scoped_grants VALUES ('operator','tenant','project','waiver-operator')").unwrap();
    db.execute(
        "INSERT INTO credentials VALUES (?,'operator',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();
    let drafts = root.join("drafts.sqlite");
    let store = Store::create(&drafts).unwrap();
    let ledger = SqliteLedger::create_governed_waivers(&root.join("ledger")).unwrap();
    let effects = SqliteEffectStore::create(&root.join("effects"), ledger.ledger_id()).unwrap();
    let clock = FixedClock::new(Timestamp::parse_strict("2026-12-01T00:00:00Z").unwrap());
    let keys = MemoryKeySource::new(60);
    let bindings = IngressBindings::new();
    let active = ActivePolicy::new(PolicyState::Absent);
    let broker = Broker::with_permit_keys(
        &active,
        &clock,
        &ledger,
        &effects,
        PermitKeys::Keyed {
            source: &keys,
            revocations: &ledger,
        },
    );
    let owner = writ_local_management::governed_owner::WaiverOwner {
        ledger: &ledger,
        broker: &broker,
        ingress: KeyedWaiverTransitions {
            directory: &root,
            adapter_id: "adapter",
            keys: &keys,
            bindings: &bindings,
            clock: &clock,
        },
    };
    let path = root.join("w.sock");
    let listener = std::os::unix::net::UnixListener::bind(&path).unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    let uid = rustix::process::geteuid().as_raw();
    let raw = b"{\"request\":{},\"seal\":null}";
    let digest = Digest::of_bytes(raw);
    fs::write(root.join(digest.hex()), raw).unwrap();
    std::thread::scope(|threads| {
        let client=threads.spawn(||{
            let mut cmd=Command::new(env!("CARGO_BIN_EXE_writ-manage-local")).arg("waivers").arg(&drafts).arg(&secret)
                .env("WRIT_MANAGEMENT_IDENTITY_DB",&identity.0).env("WRIT_WAIVER_OWNER_SOCKET",&path)
                .env("WRIT_WAIVER_OWNER_UID",uid.to_string()).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
            write!(cmd.stdin.take().unwrap(),r#"{{"version":"/manage/v1","scope":{{"tenant":"tenant","project":"project"}},"operation":"waiver_request","transition_ref":"{}","workflow_id":"w","from_state":"verifying","to_state":"accepted","expected_revision":0,"criterion_id":"review","reason":"Inspect owner checks"}}"#,digest.hex()).unwrap();
            cmd.wait_with_output().unwrap()
        });
        let stream = accept(&listener);
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_io()
            .build()
            .unwrap();
        let _guard = rt.enter();
        owner
            .serve_connection(
                tokio::net::UnixStream::from_std(stream).unwrap(),
                uid,
                &identity,
                &store,
            )
            .unwrap();
        let out = client.join().unwrap();
        assert!(!out.status.success());
        let refusal = json::parse(&out.stdout).unwrap();
        assert_eq!(
            refusal.get("error").unwrap().get("code"),
            Some(&json::s("UNAUTHORIZED"))
        );
    });
    let db = rusqlite::Connection::open(root.join("ledger")).unwrap();
    let count: i64 = db
        .query_row("SELECT count(*) FROM waiver_requests", [], |row| row.get(0))
        .unwrap();
    assert_eq!(count, 0);
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn installed_evaluator_history_binds_the_live_ledger_and_scope() {
    use writ_ledger_sqlite::SqliteLedger;
    use writ_policy_management_lab::managed_evaluator::ServiceEvaluatorInspection;

    let root = std::env::temp_dir().join(format!("writ-gov-eval-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let secret = root.join("credential");
    let token = b"a-scoped-management-credential-for-evaluators";
    common::credential(&secret, token).unwrap();
    let identity = CatalogAuthority(root.join("identity.sqlite"));
    let db = rusqlite::Connection::open(&identity.0).unwrap();
    db.execute_batch(CATALOG_SCHEMA).unwrap();
    db.execute_batch("INSERT INTO principals VALUES ('reader','management',1); INSERT INTO scoped_grants VALUES ('reader','tenant','project','viewer')").unwrap();
    db.execute(
        "INSERT INTO credentials VALUES (?,'reader',0,4102444800,0)",
        [Digest::of_bytes(token).as_str()],
    )
    .unwrap();

    let drafts = root.join("drafts.sqlite");
    let store = Store::create(&drafts).unwrap();
    let path = root.join("ledger.sqlite");
    let ledger = SqliteLedger::create(&path).unwrap();
    let fixture = root.join("fixture.sqlite");
    let fixture_ledger = SqliteLedger::create_evaluator_lab(&fixture).unwrap();
    let uid = rustix::process::geteuid().as_raw();
    let socket = root.join("e.sock");
    let invoke = |project: &str, db: &Path, expected: &str, live: bool| {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"));
        cmd.arg("evaluators")
            .arg(&drafts)
            .arg(&secret)
            .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity.0)
            .env("WRIT_EVALUATOR_LEDGER", db)
            .env("WRIT_EVALUATOR_LEDGER_ID", expected)
            .env_remove("WRIT_EVALUATOR_OWNER_SOCKET");
        if live {
            cmd.env("WRIT_EVALUATOR_OWNER_SOCKET", &socket)
                .env("WRIT_EVALUATOR_OWNER_UID", uid.to_string());
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        write!(child.stdin.take().unwrap(),r#"{{"version":"/manage/v1","scope":{{"tenant":"tenant","project":"{project}"}},"operation":"evaluator_inspect","evaluator_id":"doc-check","after":0,"limit":5}}"#).unwrap();
        json::parse(&child.wait_with_output().unwrap().stdout).unwrap()
    };
    let id = ledger.ledger_id().as_str();
    let history = invoke("project", &path, id, false);
    assert_eq!(
        history.get("result").unwrap().get("history"),
        Some(&Value::Arr(vec![]))
    );
    for refused in [
        invoke("project", &path, fixture_ledger.ledger_id().as_str(), false),
        invoke(
            "project",
            &fixture,
            fixture_ledger.ledger_id().as_str(),
            false,
        ),
        invoke("other", &path, id, false),
        invoke("project", &path, id, true),
    ] {
        assert_eq!(refused.get("ok"), Some(&Value::Bool(false)));
    }
    let listener = std::os::unix::net::UnixListener::bind(&socket).unwrap();
    fs::set_permissions(&socket, fs::Permissions::from_mode(0o600)).unwrap();
    let owner = ServiceEvaluatorInspection {
        path: path.clone(),
        ledger_id: ledger.ledger_id().clone(),
    };
    std::thread::scope(|threads| {
        let client = threads.spawn(|| invoke("project", &fixture, "wrong", true));
        let stream = accept(&listener);
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_io()
            .build()
            .unwrap();
        let _guard = runtime.enter();
        Owner::Evaluators(&owner)
            .serve_connection(
                tokio::net::UnixStream::from_std(stream).unwrap(),
                uid,
                &identity,
                &store,
            )
            .unwrap();
        assert_eq!(client.join().unwrap(), history);
    });
    fs::remove_dir_all(root).unwrap();
}

mod registry {
    use super::*;
    use writ_broker::{
        evaluator_publication::{
            EvaluatorDependencies, EvaluatorImplementation, EvaluatorImplementations,
        },
        keys::MemoryKeys,
        runner::{CommandRegistry, RegisteredCommand},
        workflow::SourceUnavailable,
    };
    use writ_policy_management_lab::{
        contract_registry::ContractRegistry,
        contracts::{ContractAuthority, ContractValidator, CurrentContractApproval},
        pack_registry::PackRegistry,
        packs::{CurrentPackPublisher, PackAuthority},
        Error as ManagementError, Result, Scope,
    };

    impl ContractAuthority for Unprovisioned {
        fn now(&self) -> Result<Timestamp> {
            Err(ManagementError::Unavailable)
        }
        fn verify(&self, _: &Value, _: &str) -> Result<Box<dyn CurrentContractApproval + '_>> {
            Err(ManagementError::Unauthorized)
        }
    }
    impl PackAuthority for Unprovisioned {
        fn now(&self) -> Result<Timestamp> {
            Err(ManagementError::Unavailable)
        }
        fn approve(&self, _: &Value, _: &str) -> Result<Box<dyn CurrentContractApproval + '_>> {
            Err(ManagementError::Unauthorized)
        }
        fn publisher(
            &self,
            _: &Scope,
            _: &str,
            _: &str,
            _: &str,
            _: &[u8],
            _: &str,
        ) -> Result<Box<dyn CurrentPackPublisher + '_>> {
            Err(ManagementError::Unauthorized)
        }
    }
    impl EvaluatorImplementations for Unprovisioned {
        fn get(
            &self,
            _: &str,
            _: &str,
            _: &str,
            _: &str,
        ) -> std::result::Result<Option<EvaluatorImplementation>, SourceUnavailable> {
            Ok(None)
        }
    }
    impl CommandRegistry for Unprovisioned {
        fn command(
            &self,
            _: &str,
            _: &str,
            _: &str,
        ) -> std::result::Result<Option<RegisteredCommand>, SourceUnavailable> {
            Ok(None)
        }
    }

    #[test]
    fn installed_registries_use_configured_peers_and_keep_their_local_reads() {
        let root = std::env::temp_dir().join(format!("writ-reg-owner-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let token = b"registry-viewer-credential-for-owner";
        let secret = root.join("credential");
        common::credential(&secret, token).unwrap();
        let identity = CatalogAuthority(root.join("identity.sqlite"));
        let db = rusqlite::Connection::open(&identity.0).unwrap();
        db.execute_batch(CATALOG_SCHEMA).unwrap();
        db.execute_batch("INSERT INTO principals VALUES ('reader','management',1); INSERT INTO scoped_grants VALUES ('reader','tenant','project','viewer')").unwrap();
        db.execute(
            "INSERT INTO credentials VALUES (?,'reader',0,4102444800,0)",
            [Digest::of_bytes(token).as_str()],
        )
        .unwrap();

        let drafts = root.join("drafts");
        let store = Store::create(&drafts).unwrap();
        let ledger = writ_ledger_sqlite::SqliteLedger::create(&root.join("evaluator")).unwrap();
        let capability = ledger.pack_evaluators().unwrap();
        let registry_path = root.join("registry");
        let contracts = ContractRegistry::create_service_pack_owner(
            &registry_path,
            Scope {
                tenant: "tenant".into(),
                project: "project".into(),
            },
            &["sample-pack".into()],
            &Unprovisioned,
            ContractValidator::new("/usr/bin/python3").unwrap(),
            &capability,
        )
        .unwrap();
        let rings = MemoryKeys::new();
        let packs = PackRegistry::new_service(
            &contracts,
            capability,
            EvaluatorDependencies {
                implementations: &Unprovisioned,
                commands: &Unprovisioned,
                runner_keys: &rings,
            },
            &Unprovisioned,
        );
        let pack_db = rusqlite::Connection::open(&registry_path).unwrap();
        let registry_id: String = pack_db
            .query_row(
                "SELECT registry_identity FROM pack_owner WHERE singleton=1",
                [],
                |row| row.get(0),
            )
            .unwrap();
        let socket = root.join("r.sock");
        let listener = std::os::unix::net::UnixListener::bind(&socket).unwrap();
        fs::set_permissions(&socket, fs::Permissions::from_mode(0o600)).unwrap();
        let uid = rustix::process::geteuid().as_raw();
        for (family, endpoint, owner, operation) in [
            (
                "contracts",
                "WRIT_CONTRACT_OWNER",
                Owner::Contracts(&contracts),
                r#""operation":"contracts.browse""#,
            ),
            (
                "packs",
                "WRIT_PACK_OWNER",
                Owner::Packs(&packs),
                r#""operation":"packs.history","pack_id":"sample-pack""#,
            ),
        ] {
            for html in [false, true] {
                let invoke = |live| {
                    let mut cmd = Command::new(env!("CARGO_BIN_EXE_writ-manage-local"));
                    cmd.arg(family)
                        .arg(&drafts)
                        .arg(&secret)
                        .env("WRIT_MANAGEMENT_IDENTITY_DB", &identity.0)
                        .env("WRIT_CUSTOM_CONTRACT_DB", &registry_path)
                        .env("WRIT_CONTRACT_PYTHON", "/usr/bin/python3")
                        .env("WRIT_PACK_REGISTRY_DB", &registry_path)
                        .env("WRIT_PACK_REGISTRY_ID", &registry_id)
                        .env_remove(format!("{endpoint}_SOCKET"));
                    if live {
                        cmd.env(format!("{endpoint}_SOCKET"), &socket)
                            .env(format!("{endpoint}_UID"), uid.to_string())
                            .env("WRIT_CUSTOM_CONTRACT_DB", root.join("unselected"))
                            .env("WRIT_PACK_REGISTRY_DB", root.join("unselected"));
                    }
                    if html {
                        cmd.arg("--html");
                    }
                    let mut child = cmd
                        .stdin(Stdio::piped())
                        .stdout(Stdio::piped())
                        .spawn()
                        .unwrap();
                    write!(child.stdin.take().unwrap(),r#"{{"version":"/manage/v1","scope":{{"tenant":"tenant","project":"project"}},{operation}}}"#).unwrap();
                    let result = child.wait_with_output().unwrap();
                    assert!(
                        result.status.success(),
                        "{:?}",
                        String::from_utf8_lossy(&result.stdout)
                    );
                    result.stdout
                };
                let local = invoke(false);
                std::thread::scope(|threads| {
                    let client = threads.spawn(|| invoke(true));
                    let stream = accept(&listener);
                    let runtime = tokio::runtime::Builder::new_current_thread()
                        .enable_io()
                        .build()
                        .unwrap();
                    let _guard = runtime.enter();
                    owner
                        .serve_connection(
                            tokio::net::UnixStream::from_std(stream).unwrap(),
                            uid,
                            &identity,
                            &store,
                        )
                        .unwrap();
                    assert_eq!(client.join().unwrap(), local);
                });
            }
        }
        fs::remove_dir_all(root).unwrap();
    }
}
