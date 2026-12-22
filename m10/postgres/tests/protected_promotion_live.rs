//! Ordinary protected transitions through the sealed worker and D-052 publisher.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

#[path = "support/m4_channel.rs"]
mod m4_channel;
#[path = "support/mixed_signoff.rs"]
mod mixed_signoff;
#[path = "support/promotion_grant.rs"]
mod promotion_grant;

#[path = "support/delegated_promotion.rs"]
mod delegated_promotion;

#[path = "support/transport.rs"]
mod transport;

use postgres::Config;
use std::sync::atomic::{AtomicBool, Ordering};
use writ_broker::{
    clock::FixedClock,
    evaluator_publication::*,
    execute::{Broker, PermitKeys},
    ingress::{IngressBindings, Seal},
    keys::{IngressKey, KeyId, KeyPurpose, KeyValidity, Material, MemoryKeySource},
    policy::{ActivePolicy, PolicyState},
    runner::{CommandRegistry, RegisteredCommand},
    store::Timestamp,
    workflow::*,
    writ_kernel::{
        contracts::CriterionClass,
        json::{self, Value},
        policy::load_bundle,
    },
};
use writ_ledger_postgres::{
    MigrationBinding, PostgresEffectAdapter, PostgresLedger, PostgresPromotionKeys, PostgresWorker,
};

const T: &str = "promotion-test";
const P: &str = "project";

struct Sources {
    input: Value,
    admitted: AtomicBool,
}
// The disposable guard supplies the same two selections a signed policy owner
// would pin; actual signing and deployment admission have their own gates.
struct FixtureSelection {
    ordinary: writ_broker::quorum_policy::QuorumRequirements,
    strict: writ_broker::quorum_policy::QuorumRequirements,
    high_stakes: AtomicBool,
}
impl FixtureSelection {
    fn new(sources: &Sources) -> Self {
        use std::collections::BTreeMap;
        use writ_broker::{
            quorum_policy::QuorumRequirements, writ_kernel::contracts::AcceptanceRequirements,
        };
        let requirements =
            AcceptanceRequirements::from_value(sources.input.get("requirements").unwrap()).unwrap();
        Self {
            ordinary: QuorumRequirements::new(requirements.clone(), BTreeMap::new()),
            strict: QuorumRequirements::new(
                requirements,
                BTreeMap::from([(
                    "build".into(),
                    BTreeMap::from([
                        ("ci-runner".into(), "group-one".into()),
                        ("ci-two".into(), "group-two".into()),
                    ]),
                )]),
            ),
            high_stakes: AtomicBool::new(false),
        }
    }
}
impl writ_broker::quorum_policy::QuorumPolicyGuard for FixtureSelection {
    fn current(
        &self,
        t: &str,
        p: &str,
        _at: Timestamp,
    ) -> Result<&writ_broker::quorum_policy::QuorumRequirements, writ_broker::refusal::Refusal>
    {
        if (t, p) != (T, P) {
            return Err(writ_broker::refusal::Refusal::AcceptancePolicyUnavailable);
        }
        Ok(if self.high_stakes.load(Ordering::SeqCst) {
            &self.strict
        } else {
            &self.ordinary
        })
    }
}
struct Attempt {
    envelope: json::Digest,
    members: std::collections::BTreeMap<String, json::Digest>,
}
impl CurrentAttempt for Attempt {
    fn record_id(&self) -> &str {
        "acc-quorum"
    }
    fn attempt_id(&self) -> &str {
        "attempt-quorum"
    }
    fn record_digest(&self) -> &json::Digest {
        &self.envelope
    }
    fn members(&self) -> &std::collections::BTreeMap<String, json::Digest> {
        &self.members
    }
}
impl AcceptanceRecordSource for Sources {
    fn current_attempt(
        &self,
        scope: &AttemptScope<'_>,
    ) -> Result<Option<Box<dyn CurrentAttempt + '_>>, SourceUnavailable> {
        if (
            scope.workflow.tenant_id.as_str(),
            scope.workflow.project_id.as_str(),
            scope.workflow.workflow_id.as_str(),
            scope.task_id,
            scope.revision,
            scope.from_state,
            scope.to_state,
        ) != (T, P, "wf-quorum", "task-1", 0, "verifying", "accepted")
        {
            return Err(SourceUnavailable);
        }
        let members = ["attestation", "second"]
            .into_iter()
            .map(|k| {
                let v = self.input.get(k).unwrap();
                (
                    v.get("attestation_id")
                        .unwrap()
                        .as_str()
                        .unwrap()
                        .to_owned(),
                    json::digest(v).unwrap(),
                )
            })
            .collect();
        Ok(Some(Box::new(Attempt {
            envelope: json::digest(self.input.get("record").unwrap()).unwrap(),
            members,
        })))
    }
    fn record(&self, t: &str, p: &str, id: &str) -> Result<Option<Value>, SourceUnavailable> {
        let envelope = self.input.get("record").unwrap();
        let expected = envelope
            .get("record")
            .unwrap()
            .get("acceptance_record_id")
            .unwrap()
            .as_str();
        Ok(((t, p) == (T, P) && Some(id) == expected).then(|| envelope.clone()))
    }
}
impl AttestationSource for Sources {
    fn attestation(&self, t: &str, p: &str, id: &str) -> Result<Option<Value>, SourceUnavailable> {
        let Some(attestation) = ["attestation", "second"]
            .into_iter()
            .filter_map(|k| self.input.get(k))
            .find(|a| a.get("attestation_id").and_then(Value::as_str) == Some(id))
        else {
            return Ok(None);
        };
        Ok(
            ((t, p) == (T, P) && Some(id) == attestation.get("attestation_id").unwrap().as_str())
                .then(|| attestation.clone()),
        )
    }
}
impl SnapshotStore for Sources {
    fn check(
        &self,
        t: &str,
        p: &str,
        id: &str,
        digest: &str,
    ) -> Result<SnapshotCheck, SourceUnavailable> {
        Ok(
            if (t, p, id) == (T, P, "snap-1")
                && digest == json::Digest::of_bytes(b"immutable fixture").as_str()
            {
                SnapshotCheck::Matches
            } else {
                SnapshotCheck::Differs
            },
        )
    }
}
struct Fence;
impl EvidenceFence for Fence {}
impl EvidenceCatalog for Sources {
    fn resolve<'a>(
        &'a self,
        t: &str,
        p: &str,
        d: &[&str],
    ) -> Result<Box<dyn EvidenceFence + 'a>, SourceUnavailable> {
        if (t, p) == (T, P)
            && d == [json::Digest::of_bytes(b"resolved").as_str()]
            && self.admitted.load(Ordering::SeqCst)
        {
            Ok(Box::new(Fence))
        } else {
            Err(SourceUnavailable)
        }
    }
}
fn command() -> RegisteredCommand {
    RegisteredCommand {
        command_id: "cargo-test".into(),
        program: b"fixture".to_vec(),
        args: vec![],
        env: vec![],
    }
}
impl CommandRegistry for Sources {
    fn command(
        &self,
        t: &str,
        p: &str,
        id: &str,
    ) -> Result<Option<RegisteredCommand>, SourceUnavailable> {
        Ok(((t, p, id) == (T, P, "cargo-test")).then(command))
    }
}
impl EvaluatorImplementations for Sources {
    fn get(
        &self,
        t: &str,
        p: &str,
        id: &str,
        version: &str,
    ) -> Result<Option<EvaluatorImplementation>, SourceUnavailable> {
        Ok(((t, p, version) == (T, P, "1.4.0")
            && matches!(id, "ci-runner" | "ci-two" | "approval-service"))
        .then(|| EvaluatorImplementation {
            class: if id == "approval-service" {
                CriterionClass::Human
            } else {
                CriterionClass::Mechanical
            },
            command: (id != "approval-service")
                .then(|| ("cargo-test".into(), command().digest().unwrap())),
            implementation_digest: format!("sha256:{}", "1".repeat(64)),
            environment_digest: format!("sha256:{}", "2".repeat(64)),
            attestation_key_id: if id == "ci-two" {
                "runner-key-2"
            } else {
                "runner-key-1"
            }
            .into(),
        }))
    }
}
struct Publisher<'a>(&'a str, Timestamp);
impl EvaluatorPublisher for Publisher<'_> {
    fn current(&self) -> Result<impl CurrentEvaluatorPublisher + '_, AdminRefusal> {
        Ok(self)
    }
}
impl CurrentEvaluatorPublisher for &Publisher<'_> {
    fn approve(
        &self,
        intent: &EvaluatorIntent,
        presentation: &AdminPresentation<'_>,
        _: Timestamp,
    ) -> Result<PublisherApproval, AdminRefusal> {
        if self.0 != intent.fingerprint() || presentation.credential != b"disposable-human" {
            return Err(AdminRefusal::Unauthorized);
        }
        Ok(PublisherApproval {
            operator: AuthorizedOperator {
                id: "alice".into(),
                issuer: "fixture".into(),
                channel: "publisher".into(),
                evidence_ref: "test-human".into(),
            },
            ceremony: format!("promotion-publisher-test-{}", &self.0[7..20]),
            issued_at: self.1,
            expires_at: self.1.plus_seconds(60),
        })
    }
}

fn keys_for_lineage(now: Timestamp) -> MemoryKeySource {
    let mut keys = MemoryKeySource::new(0);
    for (label, byte) in [("ingress/lifecycle", 31), ("ingress/session-host", 33)] {
        assert!(keys.insert(
            KeyId::parse(label).unwrap(),
            Material::new(KeyPurpose::Ingress, vec![byte; 32]).unwrap(),
            KeyValidity::new(now, now.plus_seconds(600)).unwrap()
        ));
    }
    keys
}

#[test]
#[ignore = "requires a fresh PostgreSQL TLS promotion fixture"]
fn verified_mechanical_evidence_is_consumed_once_and_replays_after_reconnect() {
    let input =
        json::parse(&std::fs::read(std::env::var("WRIT_PROMOTION_INPUT").unwrap()).unwrap())
            .unwrap();
    let sources = Sources {
        input,
        admitted: AtomicBool::new(false),
    };
    let ca = std::fs::read(std::env::var("WRIT_M10_TEST_POSTGRES_CA").unwrap()).unwrap();
    let config = |var: &str| std::env::var(var).unwrap().parse::<Config>().unwrap();
    let mut worker_config = config("WRIT_M10_TEST_POSTGRES_WORKER_DSN");
    worker_config.application_name("writ-disposable-promotion-recovery");
    let publisher_config = config("WRIT_M10_TEST_POSTGRES_TAKEOVER_DSN");
    let scope = MigrationBinding::new(T.into(), P.into(), "a".repeat(64), "b".repeat(64)).unwrap();
    let connect = |cfg| PostgresLedger::connect_tls(cfg, &ca, scope.clone(), 1).unwrap();
    let ledger = connect(&worker_config);
    let publisher_ledger = connect(&publisher_config);
    let mut target_cfg = worker_config.clone();
    target_cfg
        .dbname("fixture_effect")
        .application_name("writ-disposable-promotion-target");
    let target = PostgresEffectAdapter::connect_tls(
        &target_cfg,
        &ca,
        scope.clone(),
        1,
        "promotion-sink".into(),
        |_, _| panic!("promotion called sink"),
    )
    .unwrap();
    let now = Timestamp::parse_strict("2026-11-07T11:00:00Z").unwrap();
    let clock = FixedClock::new(now);
    let active = ActivePolicy::new(PolicyState::loaded(
        load_bundle(sources.input.get("bundle").unwrap()).unwrap(),
    ));
    let mut keys = MemoryKeySource::new(0);
    for (purpose, id, byte) in [
        (KeyPurpose::Ingress, "promotion", 17),
        (KeyPurpose::Ingress, "lifecycle", 31),
        (KeyPurpose::Ingress, "session-host", 33),
        (KeyPurpose::Ingress, "withdrawn", 27),
        (KeyPurpose::AcceptanceRecord, "acc-key-1", 19),
        (KeyPurpose::RunnerAttestation, "runner-key-1", 23),
        (KeyPurpose::RunnerAttestation, "runner-key-2", 29),
    ] {
        assert!(keys.insert(
            KeyId::parse(&format!("{}/{id}", purpose.as_str())).unwrap(),
            Material::new(purpose, vec![byte; 32]).unwrap(),
            KeyValidity::new(now, now.plus_seconds(600)).unwrap()
        ));
    }
    let id = KeyId::parse("ingress/promotion").unwrap();
    let mut bindings = IngressBindings::new();
    assert!(bindings.bind("writ-host-adapter:fixture", id.clone()));
    let request = sources.input.get("request").unwrap();
    let seal = Seal::create_keyed(
        request,
        "writ-host-adapter:fixture",
        &id,
        &IngressKey::from_bytes(vec![17; 32]).unwrap(),
    )
    .unwrap()
    .to_value();
    let selection = FixtureSelection::new(&sources);
    let worker = PostgresWorker::new(&ledger, &target, &active, &clock, &keys, &bindings)
        .unwrap()
        .with_promotion_sources(&sources, &sources, &sources, &sources, &selection);
    let human = sources.input.get("human").is_some();
    let quorum = sources.input.get("second").is_some();
    selection.high_stakes.store(quorum, Ordering::SeqCst);
    if let Some(fixture) = sources.input.get("mixed") {
        sources.admitted.store(true, Ordering::SeqCst);
        let m4_config = config("WRIT_M10_TEST_POSTGRES_M4_DSN");
        let m4 =
            connect(&m4_config).with_m4_channel(m4_channel::test_channel().unwrap(), clock.clone());
        mixed_signoff::exercise(
            fixture,
            worker,
            &publisher_ledger,
            m4,
            keys_for_lineage(now),
            &clock,
        );
        if fixture.get("grant_required") == Some(&Value::Bool(true)) {
            login_crossing_deadline(connect(&m4_config), now);
        }
        return;
    }
    if sources.input.get("session_case").is_some() {
        let m4 = connect(&config("WRIT_M10_TEST_POSTGRES_M4_DSN"));
        delegated_promotion::exercise(
            &sources,
            &ledger,
            &publisher_ledger,
            &keys,
            &clock,
            worker,
            m4,
        );
        return;
    }
    let promote = || worker.promote(request, &seal, None).unwrap().result;
    assert_eq!(
        promote().unwrap_err().code(),
        "ACCEPTANCE_EVIDENCE_UNAVAILABLE"
    );
    sources.admitted.store(true, Ordering::SeqCst);
    let publish = !quorum || std::env::var_os("WRIT_QUORUM_PUBLISH").is_some();
    if publish {
        assert_eq!(promote().unwrap_err().code(), "EVALUATOR_UNREGISTERED");
    }
    let intent = EvaluatorIntent::new(
        if human {
            2
        } else if quorum {
            1
        } else {
            0
        },
        AdminRequest::RegisterEvaluator {
            entry: sources.input.get("entry").unwrap().clone(),
        },
    )
    .unwrap();
    let publisher = Publisher(intent.fingerprint(), now);
    let presentation = AdminPresentation {
        operator: "alice",
        channel: "publisher",
        credential: b"disposable-human",
    };
    let signing = PostgresPromotionKeys::new(&keys, &clock);
    let dependencies = EvaluatorDependencies {
        implementations: &sources,
        commands: &sources,
        runner_keys: &signing,
    };
    let custody = Broker::with_permit_keys(
        &active,
        &clock,
        &publisher_ledger,
        &target,
        PermitKeys::Keyed {
            source: &keys,
            revocations: &publisher_ledger,
        },
    );
    if publish {
        custody
            .publish_evaluator(&publisher, &presentation, &dependencies, &intent)
            .unwrap()
            .unwrap();
    }
    if human {
        use writ_broker::approval::{NewSignoff, SignoffExclusions};
        use writ_broker::approval_store::{signoff_binding, CeremonyOp};
        use writ_broker::human::SubjectId;
        assert_eq!(promote().unwrap_err().code(), "SIGNOFF_UNKNOWN");
        assert_eq!(
            worker.request_signoff(request, &seal).unwrap(),
            vec!["human-id"]
        );
        let binding = NewSignoff {
            signoff_id: "human-id".into(),
            tenant_id: T.into(),
            project_id: P.into(),
            task_id: "task-1".into(),
            workflow_id: "wf-human".into(),
            from_state: "verifying".into(),
            to_state: "accepted".into(),
            acceptance_record_id: "acc-human".into(),
            criterion_id: "review".into(),
            artifact_snapshot_id: "snap-1".into(),
            artifact_digest: json::Digest::of_bytes(b"immutable fixture").as_str().into(),
            acceptance_policy_id: "accept-code-review".into(),
            acceptance_policy_version: "3".into(),
            acceptance_policy_bundle_sha: format!("sha256:{}", "a".repeat(64)),
            state_revision: 0,
        };
        let requested = now.plus_seconds(60);
        let exclusions = SignoffExclusions {
            requesters: vec![SubjectId::new(
                "writ-host-adapter:fixture",
                "agent:session-1",
            )],
            artifact_changers: vec![SubjectId::new("fixture", "alice")],
            policy_changers: vec![SubjectId::new("fixture", "alice")],
            ..Default::default()
        };
        let digest = signoff_binding(&binding, &exclusions, requested)
            .unwrap()
            .context_fingerprint;
        let op = CeremonyOp::Signoff {
            binding: Box::new(binding),
            parties: Default::default(),
            requested_expires_at: Some(requested),
        };
        let m4 = connect(&config("WRIT_M10_TEST_POSTGRES_M4_DSN"))
            .with_m4_channel(m4_channel::test_channel().unwrap(), FixedClock::new(now));
        let signer = SubjectId::new("writ-local", "promo-reviewer");
        assert!(m4
            .begin_signoff(&op, &signer, "stale", "wrong-display")
            .unwrap()
            .is_err());
        let issued = m4
            .begin_signoff(&op, &signer, "sign", digest.as_str())
            .unwrap()
            .unwrap();
        let finish = || {
            m4.finish_signoff(
                "human-id",
                &issued.challenge_id,
                "sign",
                b"ok:promotion-passkey",
            )
            .unwrap()
            .unwrap()
        };
        let signed = finish();
        let recovered = finish();
        assert!(
            !signed.replayed && recovered.replayed && signed.ledger_seq == recovered.ledger_seq
        );
        assert_eq!(
            promote(),
            Ok(PromotionOutcome::Committed {
                revision: 1,
                receipt_id: "promotion:wf-human:1".into()
            })
        );
        assert_eq!(
            promote(),
            Ok(PromotionOutcome::Replayed {
                revision: 1,
                receipt_id: "promotion:wf-human:1".into()
            })
        );
        assert!(finish().replayed);
        let revoke = writ_broker::approval::RevocationTarget::Signoff("human-id".into());
        let challenge = m4
            .begin_revocation(&signer, &revoke, "withdraw signed criterion", "withdraw")
            .unwrap()
            .unwrap();
        m4.finish_revocation(
            &revoke,
            "withdraw signed criterion",
            &challenge.challenge_id,
            "withdraw",
            b"ok:promotion-passkey",
        )
        .unwrap()
        .unwrap();
        assert!(matches!(
            promote(),
            Ok(PromotionOutcome::Replayed { revision: 1, .. })
        ));

        return;
    }
    if quorum {
        if let Ok(reason) = std::env::var("WRIT_QUORUM_REFUSAL") {
            assert_eq!(promote().unwrap_err().code(), reason);
            return;
        }
        assert!(matches!(
            promote(),
            Ok(PromotionOutcome::Committed { revision: 1, .. })
        ));
        let reopened = connect(&worker_config);
        let retry = PostgresWorker::new(&reopened, &target, &active, &clock, &keys, &bindings)
            .unwrap()
            .with_promotion_sources(&sources, &sources, &sources, &sources, &selection);
        assert!(matches!(
            retry.promote(request, &seal, None).unwrap().result,
            Ok(PromotionOutcome::Replayed { revision: 1, .. })
        ));
        return;
    }
    selection.high_stakes.store(true, Ordering::SeqCst);
    assert_eq!(promote().unwrap_err().code(), "ACCEPTANCE_INCOMPLETE");
    selection.high_stakes.store(false, Ordering::SeqCst);
    assert_eq!(
        promote(),
        Ok(PromotionOutcome::Committed {
            revision: 1,
            receipt_id: "promotion:wf-1:1".into()
        })
    );
    // Lose this exact backend after commit. The same long-lived worker must
    // recover the durable receipt with its original login, CA and epoch.
    transport::terminate("writ-disposable-promotion-recovery", 1).unwrap();
    // A synchronous client can first learn of idle transport loss at BEGIN.
    // The caller explicitly resubmits the identical sealed operation once.
    let retry = worker.promote(request, &seal, None).and_then(|p| p.result);
    let recovered = retry.or_else(|_| worker.promote(request, &seal, None)?.result);
    assert_eq!(
        recovered,
        Ok(PromotionOutcome::Replayed {
            revision: 1,
            receipt_id: "promotion:wf-1:1".into()
        })
    );
    let reopened = connect(&worker_config);
    let after = PostgresWorker::new(&reopened, &target, &active, &clock, &keys, &bindings)
        .unwrap()
        .with_promotion_sources(&sources, &sources, &sources, &sources, &selection);
    sources.admitted.store(false, Ordering::SeqCst);
    assert_eq!(
        after.promote(request, &seal, None).unwrap().result,
        Ok(PromotionOutcome::Replayed {
            revision: 1,
            receipt_id: "promotion:wf-1:1".into()
        })
    );
    let withdrawn = KeyId::parse("ingress/withdrawn").unwrap();
    let mut old_binding = IngressBindings::new();
    assert!(old_binding.bind("writ-host-adapter:fixture", withdrawn.clone()));
    let old_worker = PostgresWorker::new(&reopened, &target, &active, &clock, &keys, &old_binding)
        .unwrap()
        .with_promotion_sources(&sources, &sources, &sources, &sources, &selection);
    let old_seal = Seal::create_keyed(
        request,
        "writ-host-adapter:fixture",
        &withdrawn,
        &IngressKey::from_bytes(vec![27; 32]).unwrap(),
    )
    .unwrap();
    assert_eq!(
        old_worker
            .promote(request, &old_seal.to_value(), None)
            .unwrap()
            .result
            .unwrap_err()
            .code(),
        "INGRESS_UNAUTHENTICATED"
    );
    assert_eq!(
        connect(&publisher_config)
            .evaluator_publication_revision(&intent)
            .unwrap(),
        Some(1)
    );
    let check_effect = |effect: &Value| {
        let wire = Seal::create_keyed(
            effect,
            "writ-host-adapter:fixture",
            &id,
            &IngressKey::from_bytes(vec![17; 32]).unwrap(),
        )
        .unwrap();
        let verified = writ_broker::ingress::verify_ingress_keyed(
            effect,
            Some(&wire.to_value()),
            &keys,
            &bindings,
            now,
        )
        .unwrap();
        writ_broker::grants::GrantService::new(&active, &clock, &reopened).reserve(
            &verified,
            writ_broker::writ_kernel::contracts::StateRevision::new(1).unwrap(),
            None,
        )
    };
    let effect = sources.input.get("effect").unwrap();
    let wrong = json::parse(
        json::canonical(effect)
            .unwrap()
            .replace("promotion:wf-1:1", "promotion:wf-1:0")
            .as_bytes(),
    )
    .unwrap();
    assert_eq!(
        check_effect(&wrong).unwrap_err().code(),
        "PROMOTION_RECEIPT_INVALID"
    );
    assert_eq!(
        check_effect(effect),
        Ok(writ_broker::grants::ReserveOutcome::Reserved)
    );
    let m4 = connect(&config("WRIT_M10_TEST_POSTGRES_M4_DSN"))
        .with_m4_channel(m4_channel::test_channel().unwrap(), FixedClock::new(now));
    for (file, workflow, protected) in [
        ("grant.json", "wf-grant", true),
        ("ordinary-grant.json", "wf-stage", false),
    ] {
        promotion_grant::exercise(
            file, workflow, protected, &ledger, &target, &active, &clock, &keys, &bindings, &m4,
            now,
        );
    }
    let reopen = sources.input.get("reopen").unwrap();
    let submit = |request: &Value| {
        let seal = Seal::create_keyed(
            request,
            "writ-host-adapter:fixture",
            &id,
            &IngressKey::from_bytes(vec![17; 32]).unwrap(),
        )
        .unwrap()
        .to_value();
        after.promote(request, &seal, None).unwrap().result
    };
    // The sealed deadline expires after preflight and before COMMIT. The
    // next caller must be able to commit exactly once at the old revision.
    struct ExpiringClock {
        now: Timestamp,
        reads: std::sync::atomic::AtomicUsize,
    }
    impl writ_broker::clock::EffectiveClock for ExpiringClock {
        fn read(&self) -> Result<writ_broker::clock::Reading, writ_broker::clock::ClockError> {
            let tick = self.reads.fetch_add(1, Ordering::SeqCst);
            FixedClock::new(if tick < 2 {
                self.now
            } else {
                self.now.plus_seconds(1)
            })
            .read()
        }
    }
    let expiring = ExpiringClock {
        now,
        reads: 0.into(),
    };
    let timed = PostgresWorker::new(&reopened, &target, &active, &expiring, &keys, &bindings)
        .unwrap()
        .with_promotion_sources(&sources, &sources, &sources, &sources, &selection);
    let deadline = json::parse(
        json::canonical(reopen)
            .unwrap()
            .replace(
                r#""deadline_at":null"#,
                r#""deadline_at":"2026-11-07T11:00:01Z""#,
            )
            .as_bytes(),
    )
    .unwrap();
    let deadline_seal = Seal::create_keyed(
        &deadline,
        "writ-host-adapter:fixture",
        &id,
        &IngressKey::from_bytes(vec![17; 32]).unwrap(),
    )
    .unwrap()
    .to_value();
    assert_eq!(
        timed
            .promote(&deadline, &deadline_seal, None)
            .unwrap()
            .result
            .unwrap_err()
            .code(),
        "TIME_UNAVAILABLE"
    );
    assert_eq!(
        submit(reopen),
        Ok(PromotionOutcome::Committed {
            revision: 2,
            receipt_id: "promotion:wf-1:2".into()
        })
    );
    assert_eq!(
        submit(reopen),
        Ok(PromotionOutcome::Replayed {
            revision: 2,
            receipt_id: "promotion:wf-1:2".into()
        })
    );
    let other = json::parse(
        json::canonical(reopen)
            .unwrap()
            .replace(r#""request_id":"reopen""#, r#""request_id":"changed""#)
            .as_bytes(),
    )
    .unwrap();
    assert_eq!(submit(&other).unwrap_err().code(), "IDEMPOTENCY_CONFLICT");

    let stored = reopened
        .workflow(&WorkflowKey {
            tenant_id: T.into(),
            project_id: P.into(),
            workflow_id: "wf-1".into(),
        })
        .unwrap()
        .unwrap();
    assert_eq!(stored.state, "verifying");
    assert_eq!(stored.last_promotion.unwrap().record_id, "acc-1");
}

/// Set the effective time to the deadline inside the verifier, after the ledger opens its transaction.
fn login_crossing_deadline(ledger: PostgresLedger, now: Timestamp) {
    use std::sync::Arc;
    use writ_broker::{
        approval::{ApprovalCode, ChallengeRefusal, CHALLENGE_TTL_SECONDS},
        clock::{ClockError, EffectiveClock, FixedClock, Reading},
        human::SubjectId,
    };

    struct VerifierClock {
        start: Timestamp,
        finished: Arc<AtomicBool>,
    }
    impl EffectiveClock for VerifierClock {
        fn read(&self) -> Result<Reading, ClockError> {
            let time = if self.finished.load(Ordering::SeqCst) {
                self.start.plus_seconds(CHALLENGE_TTL_SECONDS)
            } else {
                self.start
            };
            FixedClock::new(time).read()
        }
    }

    let finished = Arc::new(AtomicBool::new(false));
    let channel = m4_channel::test_channel_with_finish_flag(Some(finished.clone())).unwrap();
    let authority = ledger.with_m4_channel(
        channel,
        VerifierClock {
            start: now,
            finished,
        },
    );
    let subject = SubjectId::new("writ-local", "promo-reviewer");
    let issued = authority
        .begin_read_session(&subject, "late-page", "late-login")
        .unwrap()
        .unwrap();
    assert_eq!(issued.expires_at, now.plus_seconds(CHALLENGE_TTL_SECONDS));
    assert_eq!(
        authority
            .finish_read_session(
                &subject,
                "late-page",
                &issued.challenge_id,
                "late-login",
                b"ok:promotion-passkey"
            )
            .unwrap()
            .unwrap_err(),
        ApprovalCode::ChallengeInvalid(ChallengeRefusal::Expired)
    );
}
