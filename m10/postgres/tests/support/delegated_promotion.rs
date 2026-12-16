//! Exercise the scoped lifecycle writer and presenter on their separate logins.
use super::*;
use writ_ledger_postgres::{
    session_chain::{SessionBinding, SessionRef, SessionScope},
    CurrentSession, PostgresSessionIssuer, SessionSource,
};

struct Current<'a>(&'a Value, Value);
impl CurrentSession for Current<'_> {
    fn connection(&self) -> SessionBinding<'_> {
        SessionBinding {
            scope: SessionScope {
                tenant: T,
                project: P,
            },
            session: SessionRef {
                id: "child",
                generation: 1,
            },
            principal: "agent:session-1",
            agent: "child-agent",
        }
    }
    fn head(&self) -> (&Value, &Value) {
        (self.0, &self.1)
    }
}
struct Service<'a>(&'a Current<'a>);
impl SessionSource for Service<'_> {
    fn current(
        &self,
        _: &Value,
    ) -> Result<Box<dyn CurrentSession + '_>, writ_broker::refusal::Refusal> {
        Ok(Box::new(Current(self.0 .0, self.0 .1.clone())))
    }
}
fn sign(doc: &Value, realm: &str, label: &str, key: u8) -> Value {
    Seal::create_keyed(
        doc,
        realm,
        &KeyId::parse(label).unwrap(),
        &IngressKey::from_bytes(vec![key; 32]).unwrap(),
    )
    .unwrap()
    .to_value()
}
pub(super) fn exercise<F: Fn(&str, &str) -> Result<(), writ_broker::store::StoreError> + Sync>(
    sources: &Sources,
    ledger: &PostgresLedger,
    issuer_ledger: &PostgresLedger,
    keys: &MemoryKeySource,
    clock: &FixedClock,
    worker: PostgresWorker<'_, F>,
) {
    let fixture = sources.input.get("session_case").unwrap();
    let heads = fixture.get("heads").unwrap().as_arr().unwrap();
    let events = fixture.get("events").unwrap().as_arr().unwrap();
    let envelope = fixture.get("envelope").unwrap();
    let host = sign(
        envelope,
        "writ-host-adapter:delegated",
        "ingress/session-host",
        33,
    );
    let att = sign(
        fixture.get("attestation").unwrap(),
        "session-issuer",
        "ingress/lifecycle",
        31,
    );
    let seals: Vec<_> = heads
        .iter()
        .map(|v| sign(v, "session-issuer", "ingress/lifecycle", 31))
        .collect();
    let mut prev = fixture.get("empty").unwrap().as_str().unwrap();
    let writer = PostgresSessionIssuer::new(issuer_ledger, keys, clock);
    let wrong = PostgresSessionIssuer::new(ledger, keys, clock);
    assert!(wrong.append(prev, &events[0], &seals[0]).is_err());
    for i in 0..2 {
        assert!(writer.append(prev, &events[i], &host).is_err());
        let next = writer.append(prev, &events[i], &seals[i]).unwrap();
        assert_eq!(writer.append(prev, &events[i], &seals[i]).unwrap(), next);
        prev = heads[i].get("history").unwrap().as_str().unwrap();
        assert_eq!(next, prev);
    }
    let current = Current(&heads[1], seals[1].clone());
    let service = Service(&current);
    let worker = worker.with_session_source(&service);
    assert!(worker
        .promote_delegated(envelope, &att, &host, None)
        .unwrap()
        .result
        .is_err());
    let first = worker
        .promote_delegated(envelope, &host, &att, None)
        .unwrap()
        .result;
    assert!(
        matches!(first, Ok(PromotionOutcome::Committed { revision: 1, .. })),
        "{first:?}"
    );
    assert!(matches!(
        worker
            .promote_delegated(envelope, &host, &att, None)
            .unwrap()
            .result,
        Ok(PromotionOutcome::Replayed { revision: 1, .. })
    ));
    sources.admitted.store(true, Ordering::SeqCst);
    let protected = fixture.get("protected").unwrap();
    let protected_host = sign(
        protected,
        "writ-host-adapter:delegated",
        "ingress/session-host",
        33,
    );
    let protected_att = sign(
        fixture.get("protected_attestation").unwrap(),
        "session-issuer",
        "ingress/lifecycle",
        31,
    );
    let accepted = worker
        .promote_delegated(protected, &protected_host, &protected_att, None)
        .unwrap()
        .result;
    assert!(
        matches!(
            accepted,
            Ok(PromotionOutcome::Committed { revision: 2, .. })
        ),
        "{accepted:?}"
    );
    writer.append(prev, &events[2], &seals[2]).unwrap();
    assert!(worker
        .promote_delegated(envelope, &host, &att, None)
        .unwrap()
        .result
        .is_err());
}
