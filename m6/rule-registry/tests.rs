use super::*;

fn manifest<'a>(id: &'a str) -> Manifest<'a> {
    Manifest {
        id,
        version: "1.0.0",
        owner: "fixture-owner",
        tenant: "fixture-tenant",
        class: Class::Authorization,
        action_kinds: &["fs.write"],
        priority: 10,
        failure: FailurePosture::Deny,
        evaluator: "write-policy",
        test_vectors: &["deny-unregistered", "allow-known"],
        origin: Origin::Native,
    }
}

fn registrations() -> BTreeMap<&'static str, Registration<'static>> {
    BTreeMap::from([(
        "write-policy",
        Registration {
            implementation_digest: Digest::of_bytes(b"reviewed synthetic evaluator"),
            enforcement_point: "fixture-kernel",
            class: Class::Authorization,
            enforced_actions: BTreeSet::from(["fs.read", "fs.write"]),
            exercised_vectors: BTreeSet::from(["allow-known", "deny-unregistered"]),
        },
    )])
}

#[test]
fn complete_coverage_compiles_deterministically() {
    let first = manifest("First");
    let second = Manifest {
        priority: 11,
        ..manifest("Second")
    };
    let registrations = registrations();
    let bindings = compile(&[second, first], &registrations).unwrap();
    assert_eq!(
        bindings,
        compile(
            &[
                manifest("First"),
                Manifest {
                    priority: 11,
                    ..manifest("Second")
                }
            ],
            &registrations
        )
        .unwrap(),
    );
    assert_eq!(bindings[0].policy_id, "First");
    assert_eq!(
        bindings[0].implementation_digest,
        registrations["write-policy"].implementation_digest
    );
    assert_eq!(bindings[0].enforcement_point, "fixture-kernel");
    assert_eq!(
        bindings[0].test_vectors,
        registrations["write-policy"].exercised_vectors
    );
}

#[test]
fn uncovered_and_unreviewed_rules_cannot_yield_a_partial_result() {
    let manifests = [
        manifest("Passed"),
        Manifest {
            origin: Origin::UnreviewedImport,
            ..manifest("Imported")
        },
        Manifest {
            evaluator: "missing",
            ..manifest("Unknown")
        },
        Manifest {
            test_vectors: &["unrun"],
            ..manifest("Untested")
        },
        Manifest {
            class: Class::Advisory,
            ..manifest("Advisory")
        },
    ];
    let errors = compile(&manifests, &registrations()).unwrap_err();
    for expected in [
        CompileError::UnreviewedImport("Imported"),
        CompileError::MissingEvaluator("Unknown"),
        CompileError::UnverifiedVector {
            policy_id: "Untested",
            vector: "unrun",
        },
        CompileError::AdvisoryRule("Advisory"),
    ] {
        assert!(errors.contains(&expected));
    }
}

#[test]
fn equal_precedence_requires_distinct_tenant_or_actions() {
    let rules = [
        manifest("Alpha"),
        manifest("Conflict"),
        Manifest {
            tenant: "other-tenant",
            ..manifest("NoTenantOverlap")
        },
        Manifest {
            action_kinds: &["fs.read"],
            ..manifest("NoActionOverlap")
        },
    ];
    assert_eq!(
        compile(&rules, &registrations()),
        Err(vec![CompileError::AmbiguousPrecedence {
            first: "Alpha",
            second: "Conflict",
            action: "fs.write",
        }]),
    );
}

#[test]
fn invalid_failure_posture_and_evaluator_class_fail_closed() {
    let mut registrations = registrations();
    registrations.get_mut("write-policy").unwrap().class = Class::Validation;
    let rule = Manifest {
        failure: FailurePosture::AbstainAdvisory,
        ..manifest("Bad")
    };
    assert_eq!(
        compile(&[rule], &registrations),
        Err(vec![
            CompileError::InvalidManifest("Bad"),
            CompileError::InvalidEvaluator("Bad")
        ]),
    );
}

#[test]
fn evaluator_registration_cannot_be_reused_for_another_action() {
    let rule = Manifest {
        action_kinds: &["fs.read", "workflow.transition"],
        ..manifest("WrongAction")
    };
    assert_eq!(
        compile(&[rule], &registrations()),
        Err(vec![CompileError::UnregisteredAction {
            policy_id: "WrongAction",
            action: "workflow.transition",
        }]),
    );
}

use crate::{
    coverage,
    manifest::{with_manifests, ManifestDocument, ManifestError},
    registry::{DraftRegistry, EvaluatorKey, RegistryError},
    waiver::{
        SyntheticDecision, WaiverError, WaiverFixture, WaiverRequest, WaiverRule, WaiverTarget,
    },
};
use writ_broker::human::SubjectId;
use writ_kernel::{
    acceptance,
    contracts::{
        AcceptancePolicyRef, AcceptanceRecord, AcceptanceRequirements, CriterionClass,
        CriterionStatus, CurrentState, EvaluatorTrust, RecordCriterion, RecordStatus,
        RequiredCriterion, StateRevision, Transition,
    },
    json::{self, Value},
    time::Timestamp,
};

const MANIFEST_JSON: &str = r#"{
    "manifest_version": "2.0",
    "policy_id": "Example",
    "version": "1.0.0",
    "owner": "fixture-owner",
    "tenant_scope": "fixture-tenant",
    "enforcement_class": "authorization",
    "action_kinds": ["fs.write"],
    "priority": 10,
    "failure_posture": "deny",
    "evaluator_binding": "write-policy",
    "test_vectors": ["deny-unregistered", "allow-known"],
    "expires_at": "2026-11-27T19:00:00Z",
    "publisher_signature": null
}"#;

fn time(hour: u32) -> Timestamp {
    Timestamp::parse_strict(&format!("2026-11-27T{hour:02}:00:00Z")).unwrap()
}

#[test]
fn parses_batch_and_binds_fixture_origin_outside_documents() {
    let first = ManifestDocument::parse(MANIFEST_JSON.as_bytes()).unwrap();
    let second_json = MANIFEST_JSON
        .replace("Example", "Second")
        .replace("10,", "11,");
    let second = ManifestDocument::parse(second_json.as_bytes()).unwrap();
    let r = registrations();
    let mut batch = [
        (&first, Origin::Native),
        (
            &second,
            Origin::ReviewedImport {
                review_id: "review-1",
            },
        ),
    ];
    let compile_report =
        |manifests: &[Manifest<'_>]| coverage::report(&compile(manifests, &r).unwrap()).unwrap();
    let (canonical, digest) = with_manifests(&batch, time(18), compile_report).unwrap();
    batch.reverse();
    assert_eq!(
        with_manifests(&batch, time(18), compile_report).unwrap(),
        (canonical.clone(), digest.clone())
    );
    assert_eq!(Digest::of_bytes(canonical.as_bytes()), digest);
    assert!(canonical.contains("review-1"));
    assert_eq!(
        with_manifests(&batch, time(19), |_| {}),
        Err(ManifestError::Expired)
    );
}

#[test]
fn parser_rejects_unknown_duplicate_and_ill_typed_fields() {
    let duplicate = MANIFEST_JSON.replace("\"priority\": 10", "\"priority\": 10, \"priority\": 10");
    assert!(matches!(
        ManifestDocument::parse(duplicate.as_bytes()),
        Err(ManifestError::Json(_))
    ));
    let unknown = MANIFEST_JSON.replace(
        "\"priority\": 10",
        "\"priority\": 10, \"origin\": \"native\"",
    );
    assert!(matches!(
        ManifestDocument::parse(unknown.as_bytes()),
        Err(ManifestError::UnknownField(field)) if field == "origin"
    ));
    for (input, field) in [
        (
            MANIFEST_JSON.replace("\"2.0\"", "\"1.0\""),
            "manifest_version",
        ),
        (
            MANIFEST_JSON.replace("19:00:00Z", "25:00:00Z"),
            "expires_at",
        ),
        (
            MANIFEST_JSON.replace("\"fs.write\"", "\"fs.write\", \"fs.write\""),
            "action_kinds",
        ),
        (
            MANIFEST_JSON.replace("\"priority\": 10", "\"priority\": false"),
            "priority",
        ),
    ] {
        assert!(matches!(
            ManifestDocument::parse(input.as_bytes()),
            Err(ManifestError::InvalidField(actual)) if actual == field
        ));
    }
}

#[test]
fn compile_and_diagnostics_are_invariant_under_all_three_rule_permutations() {
    let registrations = registrations();
    for conflict in [false, true] {
        let make = |index| Manifest {
            priority: if conflict { 10 } else { index as i64 },
            ..manifest(["Alpha", "Bravo", "Charlie"][index])
        };
        let expected = compile(&[make(0), make(1), make(2)], &registrations);
        for order in [
            [0, 1, 2],
            [0, 2, 1],
            [1, 0, 2],
            [1, 2, 0],
            [2, 0, 1],
            [2, 1, 0],
        ] {
            assert_eq!(compile(&order.map(make), &registrations), expected);
        }
        assert_eq!(expected.is_err(), conflict);
    }
}

#[test]
fn coverage_digest_changes_when_fixture_implementation_changes() {
    let mut registrations = registrations();
    let first = compile(&[manifest("Alpha")], &registrations).unwrap();
    let (canonical, digest) = coverage::report(&first).unwrap();
    assert!(coverage::verify(&first, canonical.as_bytes(), &digest).unwrap());
    let noncanonical = format!("{canonical}\n");
    assert!(!coverage::verify(&first, noncanonical.as_bytes(), &digest).unwrap());
    let different_digest = Digest::of_bytes(b"different report");
    assert!(!coverage::verify(&first, canonical.as_bytes(), &different_digest).unwrap());
    registrations
        .get_mut("write-policy")
        .unwrap()
        .implementation_digest = Digest::of_bytes(b"new evaluator");
    let second = compile(&[manifest("Alpha")], &registrations).unwrap();
    assert_ne!(digest, coverage::report(&second).unwrap().1);
    assert!(!coverage::verify(&second, canonical.as_bytes(), &digest).unwrap());
}

fn entry(
    revision: i64,
    version: &str,
    project: &str,
    implementation: &str,
    revoked: bool,
) -> Value {
    let digest = Digest::of_bytes(implementation.as_bytes());
    let mut value = json::obj([
        ("contract_version", json::s("evaluator-registry-entry/1")),
        ("evaluator_id", json::s("fixture")),
        ("evaluator_version", json::s(version)),
        ("class", json::s("evidence")),
        ("trust", json::s("E")),
        ("implementation_digest", json::s(digest.as_str())),
        ("environment_digest", json::s(digest.as_str())),
        (
            "attestation",
            json::obj([
                ("alg", json::s("hmac-sha256")),
                ("key_id", json::s("key-1")),
            ]),
        ),
        ("criteria", Value::Arr(vec![json::s("check")])),
        (
            "scope",
            json::obj([
                ("tenant_id", json::s("tenant")),
                ("project_id", json::s(project)),
            ]),
        ),
        ("owner", json::s("owner")),
        ("publisher", json::s("publisher")),
        ("published_at", json::s("2026-11-27T17:00:00Z")),
        ("registry_revision", Value::Int(revision)),
        (
            "status",
            json::s(if revoked { "revoked" } else { "active" }),
        ),
    ]);
    if revoked {
        let Value::Obj(ref mut fields) = value else {
            unreachable!()
        };
        fields.insert("revoked_at".into(), json::s("2026-11-27T19:00:00Z"));
    }
    value
}

#[test]
fn scoped_registry_history_pages_keep_a_pinned_revision() {
    let published = entry(1, "1", "project", "first", false);
    let unrelated = entry(2, "1", "other", "other", false);
    let revoked = entry(3, "1", "project", "first", true);
    let successor = entry(4, "2", "project", "successor", false);
    let registry =
        DraftRegistry::replay([&published, &unrelated, &revoked, &successor], time(20)).unwrap();
    let first = registry.history_page("tenant", "project", 3, 0, 1).unwrap();
    assert_eq!(first.through_revision, 3);
    assert_eq!(first.entries[0].as_value(), &published);
    assert_eq!(first.next_after_revision, Some(1));
    let second = registry.history_page("tenant", "project", 3, 1, 1).unwrap();
    assert_eq!(second.entries[0].as_value(), &revoked);
    assert_eq!(second.next_after_revision, None);
    let empty = registry.history_page("tenant", "project", 3, 3, 1).unwrap();
    assert!(empty.entries.is_empty());
    assert!(matches!(
        registry.history_page("tenant", "project", 3, 2, 1),
        Err(RegistryError::InvalidHistoryRange)
    ));
    assert!(matches!(
        registry.history_page("tenant", "project", 3, 0, 65),
        Err(RegistryError::InvalidHistoryRange)
    ));
    assert!(matches!(
        registry.history_page("tenant", "project", 5, 0, 1),
        Err(RegistryError::UnknownRevision)
    ));
}

#[test]
fn confirms_exact_registry_event_after_a_lost_acknowledgement() {
    let original = entry(1, "1", "project", "original", false);
    let revoked = entry(2, "1", "project", "original", true);
    let mut registry = DraftRegistry::default();

    assert!(!registry.confirms_event(0, &original).unwrap());
    registry.apply(0, &original, time(18)).unwrap();
    registry.apply(1, &revoked, time(19)).unwrap();
    assert!(registry.confirms_event(0, &original).unwrap());
    assert!(registry.confirms_event(1, &revoked).unwrap());
    assert!(!registry.confirms_event(1, &original).unwrap());
    assert!(!registry
        .confirms_event(0, &entry(1, "1", "other", "original", false))
        .unwrap());
    assert!(!registry.confirms_event(u64::MAX, &original).unwrap());
    assert_eq!(registry.revision(), 2);
}

#[test]
fn evaluator_history_replay_binds_every_event_in_the_reviewed_prefix() {
    let published = entry(1, "1", "project", "first", false);
    let other_scope = entry(2, "1", "other", "other", false);
    let revoked = entry(3, "1", "project", "first", true);
    let successor = entry(4, "2", "project", "successor", false);
    let source =
        DraftRegistry::replay([&published, &other_scope, &revoked, &successor], time(20)).unwrap();
    let reviewed = source.history_digest(3).unwrap();
    let restored =
        DraftRegistry::replay_verified([&published, &other_scope, &revoked], time(20), &reviewed)
            .unwrap();
    assert_eq!(restored.revision(), 3);
    assert_eq!(restored.history_digest(3).unwrap(), reviewed);

    let changed_scope_entry = entry(2, "1", "other", "changed", false);
    assert!(matches!(
        DraftRegistry::replay_verified(
            [&published, &changed_scope_entry, &revoked],
            time(20),
            &reviewed
        ),
        Err(RegistryError::HistoryDigestMismatch)
    ));
    assert!(matches!(
        DraftRegistry::replay_verified([&published, &other_scope], time(20), &reviewed),
        Err(RegistryError::HistoryDigestMismatch)
    ));
    assert!(matches!(
        DraftRegistry::replay_verified(
            [&published, &other_scope, &revoked, &successor],
            time(20),
            &reviewed
        ),
        Err(RegistryError::HistoryDigestMismatch)
    ));
}

#[test]
fn registry_history_enforces_scope_compare_and_set_and_terminal_revocation() {
    let mut registry = DraftRegistry::default();
    let key = EvaluatorKey {
        tenant: "tenant",
        project: "project",
        evaluator: "fixture",
        version: "1",
    };
    let wrong_project = EvaluatorKey {
        project: "other",
        ..key
    };
    let original = entry(1, "1", "project", "original", false);
    registry.apply(0, &original, time(18)).unwrap();
    assert_eq!(registry.active(key).unwrap().as_value(), &original);
    assert!(registry.active(wrong_project).is_none());

    let revoked = entry(2, "1", "project", "original", true);
    assert!(matches!(
        registry.apply(0, &revoked, time(19)),
        Err(RegistryError::RevisionConflict)
    ));
    assert!(matches!(
        registry.apply(1, &revoked, time(18)),
        Err(RegistryError::FutureEntry)
    ));
    assert!(matches!(
        registry.apply(1, &entry(2, "1", "other", "original", true), time(19)),
        Err(RegistryError::MissingVersion)
    ));
    assert!(matches!(
        registry.apply(1, &entry(2, "1", "project", "changed", true), time(19)),
        Err(RegistryError::RevocationBinding)
    ));
    assert_eq!(registry.revision(), 1);
    assert_eq!(registry.history().len(), 1);

    registry.apply(1, &revoked, time(19)).unwrap();
    assert!(registry.active(key).is_none());
    assert!(matches!(
        registry.apply(2, &entry(3, "1", "project", "original", true), time(19)),
        Err(RegistryError::RevokedVersion)
    ));
    assert!(matches!(
        registry.apply(2, &entry(3, "1", "project", "original", false), time(19)),
        Err(RegistryError::DuplicateVersion)
    ));
    registry
        .apply(2, &entry(3, "2", "project", "updated", false), time(20))
        .unwrap();
    assert!(registry
        .active(EvaluatorKey {
            version: "2",
            ..key
        })
        .is_some());
    assert_eq!(registry.history().len(), 3);
    assert!(registry.active(key).is_none());
    assert!(registry.active_at_revision(key, 0).unwrap().is_none());
    let historical = registry.active_at_revision(key, 1).unwrap().unwrap();
    assert_eq!(historical.as_value(), &original);
    assert!(registry.active_at_revision(key, 2).unwrap().is_none());
    assert!(registry.active_at_revision(key, 3).unwrap().is_none());
    assert!(registry
        .active_at_revision(wrong_project, 1)
        .unwrap()
        .is_none());
    assert!(matches!(
        registry.active_at_revision(key, 4),
        Err(RegistryError::UnknownRevision)
    ));
}

fn rubric(revision: i64, version: &str, criterion: &str) -> Value {
    json::obj([
        ("contract_version", json::s("pack-rubric-binding/1")),
        ("pack_id", json::s("fixture-pack")),
        ("pack_version", json::s("1")),
        ("rubric_id", json::s("check")),
        ("rubric_version", json::s("1")),
        ("tenant_id", json::s("tenant")),
        ("project_id", json::s("project")),
        ("evaluator_id", json::s("fixture")),
        ("evaluator_version", json::s(version)),
        ("class", json::s("evidence")),
        ("registry_revision", Value::Int(revision)),
        ("criteria", Value::Arr(vec![json::s(criterion)])),
    ])
}

#[test]
fn exact_rubric_eligibility_follows_revocation_and_replayed_history() {
    use writ_broker::evaluator_rubric::{RubricEligibility, RubricError};

    let original = entry(1, "1", "project", "original", false);
    let revoked = entry(2, "1", "project", "original", true);
    let successor = entry(3, "2", "project", "successor", false);
    let initial = DraftRegistry::replay([&original], time(20)).unwrap();
    let original_rubric = rubric(1, "1", "check");
    assert_eq!(
        initial.check_rubric("tenant", "project", &original_rubric),
        Ok(RubricEligibility::Eligible)
    );
    assert_eq!(
        initial.check_rubric("tenant", "other", &original_rubric),
        Err(RubricError::ScopeMismatch)
    );
    assert_eq!(
        initial.check_rubric("tenant", "project", &rubric(3, "1", "check")),
        Err(RubricError::EvaluatorMismatch)
    );
    assert_eq!(
        initial.check_rubric("tenant", "project", &rubric(1, "1", "missing")),
        Err(RubricError::CriterionMismatch)
    );

    let restored = DraftRegistry::replay([&original, &revoked, &successor], time(20)).unwrap();
    assert_eq!(restored.revision(), 3);
    assert_eq!(
        restored.check_rubric("tenant", "project", &original_rubric),
        Err(RubricError::EvaluatorInactive)
    );
    assert_eq!(
        restored.check_rubric("tenant", "project", &rubric(3, "2", "check")),
        Ok(RubricEligibility::Eligible)
    );
    assert!(matches!(
        restored.check_rubric_at_revision("tenant", "project", &original_rubric, 1),
        Ok(RubricEligibility::Eligible)
    ));
    assert!(matches!(
        restored.check_rubric_at_revision("tenant", "project", &original_rubric, 2),
        Err(RegistryError::InvalidRubric(RubricError::EvaluatorInactive))
    ));
    assert!(matches!(
        restored.check_rubric_at_revision("tenant", "project", &rubric(3, "2", "check"), 2),
        Err(RegistryError::InvalidRubric(RubricError::EvaluatorUnknown))
    ));
    assert!(matches!(
        restored.check_rubric_at_revision("tenant", "other", &original_rubric, 1),
        Err(RegistryError::InvalidRubric(RubricError::ScopeMismatch))
    ));
    assert!(matches!(
        restored.check_rubric_at_revision("tenant", "project", &original_rubric, 4),
        Err(RegistryError::UnknownRevision)
    ));
    assert!(matches!(
        DraftRegistry::replay([&original, &successor], time(20)),
        Err(RegistryError::RevisionConflict)
    ));
    assert!(matches!(
        DraftRegistry::replay([&original, &revoked], time(18)),
        Err(RegistryError::FutureEntry)
    ));
}

fn requirements() -> AcceptanceRequirements {
    AcceptanceRequirements {
        policy: AcceptancePolicyRef {
            acceptance_policy_id: "policy".into(),
            acceptance_policy_version: "1".into(),
            acceptance_policy_bundle_sha: Digest::of_bytes(b"waiver policy").as_str().into(),
        },
        criteria: ["check", "invariant", "undeclared"]
            .into_iter()
            .map(|id| RequiredCriterion {
                criterion_id: id.into(),
                required_class: CriterionClass::Mechanical,
            })
            .collect(),
    }
}

fn current(requirements: &AcceptanceRequirements) -> CurrentState {
    CurrentState {
        tenant_id: "tenant".into(),
        project_id: "project".into(),
        task_id: "task".into(),
        workflow_id: "workflow".into(),
        transition: Transition {
            from_state: "verifying".into(),
            to_state: "accepted".into(),
        },
        artifact_snapshot_id: "snapshot".into(),
        artifact_digest: Digest::of_bytes(b"snapshot").as_str().into(),
        policy: requirements.policy.clone(),
        state_revision: StateRevision::new(42).unwrap(),
        now: time(18),
        consumed_record_ids: vec![],
        revoked_evaluator_ids: vec![],
    }
}

fn request(current: &CurrentState) -> WaiverRequest<'_> {
    WaiverRequest {
        id: "request",
        target: WaiverTarget::from_state(current, "check"),
        requester: SubjectId::new("fixture-issuer", "requester"),
        reason: Digest::of_bytes(b"synthetic reason"),
        created_at: time(17),
        expires_at: time(19),
    }
}

fn decision<'request, 'a>(request: &'request WaiverRequest<'a>) -> SyntheticDecision<'request, 'a> {
    SyntheticDecision {
        request,
        approver: SubjectId::new("fixture-issuer", "reviewer"),
        approved: true,
        authenticated: true,
        active_scoped_approver: true,
        decided_at: time(18),
    }
}

#[test]
fn waiver_uses_exact_bindings_and_stays_waived() {
    let requirements = requirements();
    let current = current(&requirements);
    let request = request(&current);
    let mut fixture =
        WaiverFixture::new(&requirements, [("check", WaiverRule::Permitted)]).unwrap();
    let proof = decision(&request);
    let other_reason = WaiverRequest {
        reason: Digest::of_bytes(b"other reason"),
        ..request.clone()
    };
    assert_eq!(
        fixture.record(&request, &decision(&other_reason), &current),
        Err(WaiverError::BindingMismatch)
    );
    for changed in [
        CurrentState {
            tenant_id: "other".into(),
            ..current.clone()
        },
        CurrentState {
            project_id: "other".into(),
            ..current.clone()
        },
        CurrentState {
            task_id: "other".into(),
            ..current.clone()
        },
        CurrentState {
            workflow_id: "other".into(),
            ..current.clone()
        },
        CurrentState {
            state_revision: StateRevision::new(43).unwrap(),
            ..current.clone()
        },
        CurrentState {
            transition: Transition {
                from_state: "changed".into(),
                ..current.transition.clone()
            },
            ..current.clone()
        },
        CurrentState {
            artifact_snapshot_id: "changed".into(),
            ..current.clone()
        },
        CurrentState {
            artifact_digest: Digest::of_bytes(b"changed").as_str().into(),
            ..current.clone()
        },
        CurrentState {
            policy: AcceptancePolicyRef {
                acceptance_policy_version: "2".into(),
                ..current.policy.clone()
            },
            ..current.clone()
        },
    ] {
        assert_eq!(
            fixture.record(&request, &proof, &changed),
            Err(WaiverError::BindingMismatch)
        );
    }
    let expired = CurrentState {
        now: time(19),
        ..current.clone()
    };
    assert_eq!(
        fixture.record(&request, &proof, &expired),
        Err(WaiverError::Stale)
    );
    let receipt = fixture.record(&request, &proof, &current).unwrap();
    assert_eq!(receipt.criterion_status, CriterionStatus::Waived);
    assert_eq!(receipt.approver, proof.approver);
    assert_eq!(receipt.target, request.target);
    assert_eq!(
        fixture.record(&request, &proof, &current),
        Err(WaiverError::RequestUsed)
    );

    let computed_digest = Digest::of_bytes(b"typed synthetic kernel acceptance record");
    let mut record = AcceptanceRecord {
        acceptance_record_id: "record".into(),
        tenant_id: current.tenant_id.clone(),
        project_id: current.project_id.clone(),
        task_id: current.task_id.clone(),
        workflow_id: current.workflow_id.clone(),
        transition: current.transition.clone(),
        artifact_snapshot_id: current.artifact_snapshot_id.clone(),
        artifact_digest: current.artifact_digest.clone(),
        policy: current.policy.clone(),
        state_revision: current.state_revision,
        status: RecordStatus::Accepted,
        issued_at: time(18),
        expires_at: time(19),
        criteria: requirements
            .criteria
            .iter()
            .map(|requirement| RecordCriterion {
                criterion_id: requirement.criterion_id.clone(),
                mandatory: true,
                required_class: requirement.required_class,
                status: CriterionStatus::Pass,
                evaluator_id: "evaluator".into(),
                evaluator_trust: EvaluatorTrust::Mechanical,
                fresh_until: time(19),
            })
            .collect(),
        record_digest: computed_digest.as_str().into(),
        computed_digest,
    };
    assert_eq!(acceptance::check(&record, &current, &requirements), Ok(()));
    record.criteria[0].status = receipt.criterion_status;
    assert_eq!(
        acceptance::check(&record, &current, &requirements),
        Err(acceptance::AcceptanceRefusal::Incomplete)
    );
}

#[test]
fn waiver_rejects_unauthenticated_actors_and_non_waivable_criteria() {
    let requirements = requirements();
    let current = current(&requirements);
    let request = request(&current);
    let mut fixture = WaiverFixture::new(
        &requirements,
        [
            ("check", WaiverRule::Permitted),
            ("invariant", WaiverRule::InvariantDerived),
        ],
    )
    .unwrap();
    for proof in [
        SyntheticDecision {
            active_scoped_approver: false,
            ..decision(&request)
        },
        SyntheticDecision {
            authenticated: false,
            ..decision(&request)
        },
        SyntheticDecision {
            approver: request.requester.clone(),
            ..decision(&request)
        },
    ] {
        assert_eq!(
            fixture.record(&request, &proof, &current),
            Err(WaiverError::ApprovalRefused)
        );
    }
    for criterion in ["invariant", "undeclared"] {
        let restricted = WaiverRequest {
            target: WaiverTarget::from_state(&current, criterion),
            ..request.clone()
        };
        assert_eq!(
            fixture.record(&restricted, &decision(&restricted), &current),
            Err(WaiverError::NonWaivable)
        );
    }
    assert!(matches!(
        WaiverFixture::new(
            &requirements,
            [
                ("check", WaiverRule::InvariantDerived),
                ("check", WaiverRule::Permitted)
            ]
        ),
        Err(WaiverError::InvalidPolicy)
    ));
}

#[test]
fn authenticated_denial_is_terminal_but_invalid_decision_does_not_consume_request() {
    let requirements = requirements();
    let current = current(&requirements);
    let request = request(&current);
    let mut fixture =
        WaiverFixture::new(&requirements, [("check", WaiverRule::Permitted)]).unwrap();
    let unauthenticated_denial = SyntheticDecision {
        approved: false,
        authenticated: false,
        ..decision(&request)
    };
    assert_eq!(
        fixture.record(&request, &unauthenticated_denial, &current),
        Err(WaiverError::ApprovalRefused)
    );
    let denial = SyntheticDecision {
        approved: false,
        ..decision(&request)
    };
    assert_eq!(
        fixture.record(&request, &denial, &current),
        Err(WaiverError::RequestDenied)
    );
    assert_eq!(
        fixture.record(&request, &decision(&request), &current),
        Err(WaiverError::RequestUsed)
    );
}

#[test]
fn coverage_compares_additions_removals_and_exact_binding_changes() {
    use coverage::BindingChange::{Added, Changed, Removed};

    let registrations = registrations();
    let before = compile(
        &[
            manifest("Removed"),
            Manifest {
                priority: 20,
                ..manifest("Changed")
            },
            Manifest {
                priority: 30,
                ..manifest("Stable")
            },
        ],
        &registrations,
    )
    .unwrap();
    let mut after = compile(
        &[
            manifest("Added"),
            Manifest {
                priority: 20,
                owner: "other-owner",
                ..manifest("Changed")
            },
            Manifest {
                priority: 30,
                ..manifest("Stable")
            },
        ],
        &registrations,
    )
    .unwrap();
    assert!(coverage::compare(&before, &before).is_empty());
    for _ in 0..after.len() {
        after.rotate_left(1);
        assert_eq!(
            coverage::compare(&before, &after),
            [Added("Added"), Changed("Changed"), Removed("Removed")]
        );
    }
}
