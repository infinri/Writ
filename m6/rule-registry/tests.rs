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
