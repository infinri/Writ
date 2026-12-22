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
struct Service<'a> {
    head: Current<'a>,
    closed: Current<'a>,
    advanced: AtomicBool,
}
impl SessionSource for Service<'_> {
    fn current(
        &self,
        _: &Value,
    ) -> Result<Box<dyn CurrentSession + '_>, writ_broker::refusal::Refusal> {
        let current = if self.advanced.load(Ordering::SeqCst) {
            &self.closed
        } else {
            &self.head
        };
        Ok(Box::new(Current(current.0, current.1.clone())))
    }
}
struct Reviews {
    id: String,
    head: Value,
    seal: Value,
    envelope: Value,
    host: Value,
    issuer: Value,
    keys: MemoryKeySource,
}
impl SessionSource for Reviews {
    fn current(
        &self,
        _: &Value,
    ) -> Result<Box<dyn CurrentSession + '_>, writ_broker::refusal::Refusal> {
        Ok(Box::new(Current(&self.head, self.seal.clone())))
    }
}
impl writ_ledger_postgres::SessionReviewSource for Reviews {
    fn original(
        &self,
        id: &str,
    ) -> Result<writ_ledger_postgres::SessionSignatures, writ_broker::store::StoreError> {
        assert_eq!(id, self.id);
        Ok(writ_ledger_postgres::SessionSignatures {
            envelope: self.envelope.clone(),
            host_seal: self.host.clone(),
            issuer_seal: self.issuer.clone(),
        })
    }
    fn keys(&self) -> &dyn writ_broker::keys::KeySource {
        &self.keys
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
    m4: PostgresLedger,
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
    let service = Service {
        head: current,
        closed: Current(&heads[2], seals[2].clone()),
        advanced: AtomicBool::new(false),
    };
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
    let grant = fixture.get("grant").unwrap();
    let grant_host = sign(
        grant,
        "writ-host-adapter:delegated",
        "ingress/session-host",
        33,
    );
    let grant_att = sign(
        fixture.get("grant_attestation").unwrap(),
        "session-issuer",
        "ingress/lifecycle",
        31,
    );
    assert_eq!(
        worker
            .promote_delegated(grant, &grant_host, &grant_att, None)
            .unwrap()
            .result
            .unwrap_err()
            .code(),
        "APPROVAL_REQUIRED"
    );
    let display = worker
        .request_delegated_approval(grant, &grant_host, &grant_att)
        .unwrap();
    assert_eq!(
        display,
        worker
            .request_delegated_approval(grant, &grant_host, &grant_att)
            .unwrap()
    );
    let subject = writ_broker::human::SubjectId::new("writ-local", "promo-reviewer");
    let op = writ_broker::approval::ChallengeOperation::Approve;
    let now = Timestamp::parse_strict("2026-11-07T11:00:00Z").unwrap();
    // Arm a regression between the opening observation and the post-assertion check.
    struct ReviewClock<'a> {
        now: Timestamp,
        regress: &'a std::cell::Cell<u8>,
    }
    impl writ_broker::clock::EffectiveClock for ReviewClock<'_> {
        fn read(&self) -> Result<writ_broker::clock::Reading, writ_broker::clock::ClockError> {
            let tick = self.regress.get();
            self.regress.set(tick.saturating_sub(1));
            FixedClock::new(if tick == 1 {
                self.now.plus_seconds(-1)
            } else {
                self.now
            })
            .read()
        }
    }
    let regress = std::cell::Cell::new(0);
    let m4 = m4.with_m4_channel(
        m4_channel::test_channel().unwrap(),
        ReviewClock {
            now,
            regress: &regress,
        },
    );
    assert!(m4
        .begin(&display, &subject, op, "no-session")
        .unwrap()
        .is_err());
    let mut review_keys = MemoryKeySource::new(0);
    for (label, byte) in [("lifecycle", 31), ("session-host", 33)] {
        assert!(review_keys.insert(
            KeyId::parse(&format!("ingress/{label}")).unwrap(),
            Material::new(KeyPurpose::Ingress, vec![byte; 32]).unwrap(),
            KeyValidity::new(now, now.plus_seconds(600)).unwrap()
        ));
    }
    let channel = m4.with_session_reviews(std::sync::Arc::new(Reviews {
        id: display.request_id().into(),
        head: heads[1].clone(),
        seal: seals[1].clone(),
        envelope: grant.clone(),
        host: grant_host.clone(),
        issuer: grant_att.clone(),
        keys: review_keys,
    }));
    let linked = writ_broker::human::SubjectId::new("writ-local", "linked-reviewer");
    let begin = |person, key| {
        channel.begin_displayed_decision(
            display.request_id(),
            person,
            op,
            key,
            display.fingerprint().as_str(),
        )
    };
    assert_eq!(
        begin(&linked, "linked-review").unwrap().unwrap_err().code(),
        "SEPARATION_VIOLATED"
    );
    assert!(channel
        .begin_displayed_decision(
            display.request_id(),
            &subject,
            op,
            "stale-display",
            "sha256:invalid"
        )
        .unwrap()
        .is_err());
    let challenge = begin(&subject, "session-grant").unwrap().unwrap();
    let finish = || {
        channel.finish_displayed_decision(
            display.request_id(),
            op,
            &challenge.challenge_id,
            "session-grant",
            b"ok:promotion-passkey",
        )
    };
    regress.set(2);
    assert!(finish().is_err(), "regressing clock accepted an assertion");
    let outcome = finish().unwrap().unwrap();
    let writ_broker::approval_store::CeremonyResult::Approved { grant: label } = outcome.result
    else {
        panic!("expected grant")
    };
    let other = writ_broker::grants::GrantLabel::new("approval/foreign-request").unwrap();
    assert_eq!(
        worker
            .promote_delegated(grant, &grant_host, &grant_att, Some(&other))
            .unwrap()
            .result
            .unwrap_err()
            .code(),
        "GRANT_UNKNOWN"
    );
    let committed = worker
        .promote_delegated(grant, &grant_host, &grant_att, Some(&label))
        .unwrap()
        .result;
    assert!(
        matches!(
            committed,
            Ok(PromotionOutcome::Committed { revision: 3, .. })
        ),
        "{committed:?}"
    );
    assert!(matches!(
        worker
            .promote_delegated(grant, &grant_host, &grant_att, Some(&label))
            .unwrap()
            .result,
        Ok(PromotionOutcome::Replayed { revision: 3, .. })
    ));
    writer.append(prev, &events[2], &seals[2]).unwrap();
    assert!(worker
        .promote_delegated(envelope, &host, &att, None)
        .unwrap()
        .result
        .is_err());
    service.advanced.store(true, Ordering::SeqCst);
    let retry = finish().unwrap().unwrap();
    assert!(retry.replayed);
    assert_eq!(retry.ledger_seq, outcome.ledger_seq);
    assert!(worker
        .promote_delegated(protected, &protected_host, &protected_att, None)
        .unwrap()
        .result
        .is_err());
}
