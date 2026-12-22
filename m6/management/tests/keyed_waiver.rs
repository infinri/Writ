#![allow(clippy::unwrap_used)]
use std::fs;
use writ_broker::{
    clock::FixedClock,
    ingress::{IngressBindings, Seal},
    keys::{KeyId, KeyPurpose, KeyValidity, Material, MemoryKeySource},
};
use writ_kernel::{
    json::{self, Digest},
    time::Timestamp,
};
use writ_policy_management_lab::{
    managed_waiver::{KeyedWaiverTransitions, WaiverTransitions},
    Error, Scope,
};

#[test]
fn spooled_transition_requires_exact_sealed_request_and_management_identity() {
    let directory = std::env::temp_dir().join(format!("writ-waiver-spool-{}", std::process::id()));
    fs::create_dir(&directory).unwrap();
    let action = json::parse(include_bytes!("../fixtures/waiver-transition.json")).unwrap();
    let adapter = "m6-synthetic";
    let material = Material::new(KeyPurpose::Ingress, vec![0x43; 32]).unwrap();
    let id = KeyId::parse("ingress/waiver").unwrap();
    let signed = Seal::create_keyed(&action, adapter, &id, material.ingress().unwrap()).unwrap();
    let envelope = json::obj([("request", action), ("seal", signed.to_value())]).to_json_text();
    let reference = Digest::of_bytes(envelope.as_bytes()).hex().to_string();
    let path = directory.join(&reference);
    fs::write(&path, &envelope).unwrap();
    let mut bindings = IngressBindings::new();
    assert!(bindings.bind(adapter, id.clone()));
    let start = Timestamp::parse_strict("2026-12-01T00:00:00Z").unwrap();
    let mut keys = MemoryKeySource::new(5);
    assert!(keys.insert(
        id,
        material,
        KeyValidity::new(start, start.plus_seconds(120)).unwrap()
    ));
    let clock = FixedClock::new(start.plus_seconds(1));
    let source = KeyedWaiverTransitions {
        directory: &directory,
        adapter_id: adapter,
        keys: &keys,
        clock: &clock,
        bindings: &bindings,
    };
    let scope = Scope {
        tenant: "m6-lab".into(),
        project: "offline-proof".into(),
    };
    let resolve = |subject| source.resolve(&scope, &reference, subject);
    assert!(resolve(Some("fixture-waiver-requester")).is_ok());
    assert!(matches!(resolve(Some("other")), Err(Error::Unauthorized)));
    assert!(matches!(
        source.resolve(
            &Scope {
                tenant: scope.tenant.clone(),
                project: "other".into()
            },
            &reference,
            None
        ),
        Err(Error::NotFound)
    ));
    assert!(matches!(
        source.resolve(&scope, "../secret", None),
        Err(Error::InvalidRequest)
    ));
    let late = FixedClock::new(start.plus_seconds(120));
    assert!(matches!(
        (KeyedWaiverTransitions {
            clock: &late,
            ..source
        })
        .resolve(&scope, &reference, None),
        Err(Error::Unauthorized)
    ));
    fs::write(&path, "changed").unwrap();
    assert!(matches!(resolve(None), Err(Error::Unauthorized)));
    fs::remove_dir_all(directory).unwrap();
}
