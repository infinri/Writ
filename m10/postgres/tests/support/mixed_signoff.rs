//! Two independently authenticated source requests contribute to one human criterion.
use super::*;
use std::sync::atomic::{AtomicBool, AtomicUsize};
use std::sync::Arc;
use writ_broker::{
    approval_store::{CeremonyResult, ReadTarget, RecordView},
    human::SubjectId,
    refusal::Refusal,
    store::StoreError,
};
use writ_ledger_postgres::{
    session_chain::{SessionBinding, SessionRef, SessionScope},
    CurrentSession, M4PostgresAuthority, PostgresSessionIssuer, SessionSource, SignoffWitness,
};

struct Held<'a> {
    head: &'a Value,
    sig: &'a Value,
}
impl CurrentSession for Held<'_> {
    fn connection(&self) -> SessionBinding<'_> {
        SessionBinding {
            scope: SessionScope {
                tenant: T,
                project: P,
            },
            session: SessionRef {
                id: "mixed-child",
                generation: 1,
            },
            principal: "agent:session-1",
            agent: "mixed-leaf-agent",
        }
    }
    fn head(&self) -> (&Value, &Value) {
        (self.head, self.sig)
    }
}
struct Service {
    head: Value,
    sig: Value,
    actions: Vec<(Value, Value, Value)>,
    keys: MemoryKeySource,
    count: AtomicUsize,
    live: AtomicBool,
}
impl SessionSource for Service {
    fn current(&self, _: &Value) -> Result<Box<dyn CurrentSession + '_>, Refusal> {
        Ok(Box::new(Held {
            head: &self.head,
            sig: &self.sig,
        }))
    }
    fn signoff_witnesses(&self, ids: &[&str]) -> Result<Vec<SignoffWitness<'_>>, Refusal> {
        if !ids.contains(&"mixed-id") {
            return Ok(Vec::new());
        }
        self.actions
            .iter()
            .take(self.count.load(Ordering::SeqCst))
            .map(|(envelope, host, issuer)| {
                Ok(SignoffWitness {
                    signoff_id: "mixed-id".into(),
                    envelope: envelope.clone(),
                    host_seal: host.clone(),
                    issuer_seal: issuer.clone(),
                    current: if self.live.load(Ordering::SeqCst) {
                        Some(self.current(envelope)?)
                    } else {
                        None
                    },
                    keys: &self.keys,
                })
            })
            .collect()
    }
}
fn seal(doc: &Value, realm: &str, id: &str, byte: u8) -> Value {
    Seal::create_keyed(
        doc,
        realm,
        &KeyId::parse(id).unwrap(),
        &IngressKey::from_bytes(vec![byte; 32]).unwrap(),
    )
    .unwrap()
    .to_value()
}
pub(super) fn exercise<F: Fn(&str, &str) -> Result<(), StoreError> + Sync>(
    fixture: &Value,
    worker: PostgresWorker<'_, F>,
    issuer: &PostgresLedger,
    m4: M4PostgresAuthority<FixedClock>,
    keys: MemoryKeySource,
    clock: &FixedClock,
) {
    let stages = fixture.get("stages").unwrap().as_arr().unwrap();
    let publish = PostgresSessionIssuer::new(issuer, &keys, clock);
    for step in stages {
        let head = step.get("head").unwrap();
        let sig = seal(head, "session-issuer", "ingress/lifecycle", 31);
        publish
            .append(
                step.get("previous").unwrap().as_str().unwrap(),
                step.get("event").unwrap(),
                &sig,
            )
            .unwrap();
    }
    let head = stages.last().unwrap().get("head").unwrap().clone();
    let sig = seal(&head, "session-issuer", "ingress/lifecycle", 31);
    let actions = fixture
        .get("actions")
        .unwrap()
        .as_arr()
        .unwrap()
        .iter()
        .map(|v| {
            let envelope = v.get("envelope").unwrap();
            (
                envelope.clone(),
                seal(
                    envelope,
                    "writ-host-adapter:delegated",
                    "ingress/session-host",
                    33,
                ),
                seal(
                    v.get("attestation").unwrap(),
                    "session-issuer",
                    "ingress/lifecycle",
                    31,
                ),
            )
        })
        .collect();
    let service = Arc::new(Service {
        head,
        sig,
        actions,
        keys,
        count: AtomicUsize::new(2),
        live: AtomicBool::new(true),
    });
    let worker = worker.with_session_source(service.as_ref());
    for (env, host, sig) in &service.actions {
        assert_eq!(
            worker.request_delegated_signoff(env, host, sig).unwrap(),
            vec!["mixed-id"]
        );
    }
    let m4 = m4.with_signoff_sources(service.clone());
    let signer = SubjectId::new("writ-local", "promo-reviewer");
    let read = m4
        .begin_read_session(&signer, "page", "login")
        .unwrap()
        .unwrap();
    let outcome = m4
        .finish_read_session(
            &signer,
            "page",
            &read.challenge_id,
            "login",
            b"ok:promotion-passkey",
        )
        .unwrap()
        .unwrap();
    let CeremonyResult::ReadSessionOpened { session } = outcome.result else {
        panic!("read login")
    };
    let target = ReadTarget::Signoff {
        signoff_id: "mixed-id".into(),
    };
    service.count.store(1, Ordering::SeqCst);
    assert!(m4.read_record(&session, &target).unwrap().is_err());
    service.count.store(2, Ordering::SeqCst);
    let RecordView::Ceremony { op, context } = m4.read_record(&session, &target).unwrap().unwrap()
    else {
        panic!("criterion view")
    };
    let excluded = context.context.get("excluded").unwrap();
    assert_eq!(
        excluded
            .get("delegation_chain")
            .unwrap()
            .get("sources")
            .unwrap()
            .as_obj()
            .unwrap()
            .len(),
        2
    );
    assert!(excluded
        .get("requesters")
        .unwrap()
        .as_arr()
        .unwrap()
        .iter()
        .any(|p| p.get("subject").and_then(Value::as_str) == Some("ancestor")));
    let issued = m4
        .begin_signoff(
            &op,
            &signer,
            "sign",
            context.binding.context_fingerprint.as_str(),
        )
        .unwrap()
        .unwrap();
    m4.finish_signoff(
        "mixed-id",
        &issued.challenge_id,
        "sign",
        b"ok:promotion-passkey",
    )
    .unwrap()
    .unwrap();
    let (envelope, host, sig) = &service.actions[0];
    let promote = || {
        worker
            .promote_delegated(envelope, host, sig, None)
            .unwrap()
            .result
    };
    service.count.store(1, Ordering::SeqCst);
    assert!(promote().is_err());
    service.count.store(2, Ordering::SeqCst);
    service.live.store(false, Ordering::SeqCst);
    m4.finish_signoff(
        "mixed-id",
        &issued.challenge_id,
        "sign",
        b"ok:promotion-passkey",
    )
    .unwrap()
    .unwrap();
    assert!(worker
        .promote_delegated(envelope, host, sig, None)
        .map_or(true, |a| a.result.is_err()));
    service.live.store(true, Ordering::SeqCst);
    assert_eq!(
        promote(),
        Ok(PromotionOutcome::Committed {
            revision: 1,
            receipt_id: "promotion:wf-mixed:1".into()
        })
    );
    assert!(matches!(promote(), Ok(PromotionOutcome::Replayed { .. })));
}
