//! Canonical evidence of compiled fixture bindings.

use std::collections::BTreeSet;
use writ_kernel::json::{self, CanonicalError, Digest, Value};

use crate::{Binding, Class, FailurePosture, Origin};

pub const COVERAGE_CONTRACT: &str = "writ-rule-coverage-fixture/1";

fn string_set(values: &BTreeSet<&str>) -> Value {
    Value::Arr(values.iter().map(|value| json::s(value)).collect())
}

fn document(binding: &Binding<'_>) -> Value {
    let class = match binding.class {
        Class::Authorization => "authorization",
        Class::Validation => "validation",
        Class::Advisory => "advisory",
    };
    let failure = match binding.failure {
        FailurePosture::Deny => "deny",
        FailurePosture::Unavailable => "unavailable",
        FailurePosture::AbstainAdvisory => "abstain_advisory",
    };
    let origin = match binding.origin {
        Origin::Native => json::obj([("kind", json::s("native"))]),
        Origin::ReviewedImport { review_id } => json::obj([
            ("kind", json::s("reviewed_import")),
            ("review_id", json::s(review_id)),
        ]),
        Origin::UnreviewedImport => json::obj([("kind", json::s("unreviewed_import"))]),
    };
    json::obj([
        ("policy_id", json::s(binding.policy_id)),
        ("version", json::s(binding.version)),
        ("owner", json::s(binding.owner)),
        ("tenant_scope", json::s(binding.tenant)),
        ("enforcement_class", json::s(class)),
        ("action_kinds", string_set(&binding.action_kinds)),
        ("priority", Value::Int(binding.priority)),
        ("failure_posture", json::s(failure)),
        ("origin", origin),
        ("evaluator_binding", json::s(binding.evaluator_id)),
        (
            "implementation_digest",
            json::s(binding.implementation_digest.as_str()),
        ),
        ("enforcement_point", json::s(binding.enforcement_point)),
        ("test_vectors", string_set(&binding.test_vectors)),
    ])
}

/// Serialize a successful compile's rule-level coverage. The report describes
/// declared fixture coverage, with no claim that every vector covers each action.
pub fn report(bindings: &[Binding<'_>]) -> Result<(String, Digest), CanonicalError> {
    let mut rules = bindings.iter().collect::<Vec<_>>();
    rules.sort_unstable_by_key(|binding| binding.policy_id);
    let value = json::obj([
        ("contract_version", json::s(COVERAGE_CONTRACT)),
        (
            "bindings",
            Value::Arr(rules.into_iter().map(document).collect()),
        ),
    ]);
    let canonical = json::canonical(&value)?;
    let digest = Digest::of_bytes(canonical.as_bytes());
    Ok((canonical, digest))
}

/// Recompute coverage for the supplied compilation and verify the exact
/// canonical bytes and digest recorded by an earlier fixture run.
pub fn verify(
    bindings: &[Binding<'_>],
    recorded_bytes: &[u8],
    recorded_digest: &Digest,
) -> Result<bool, CanonicalError> {
    let (canonical, digest) = report(bindings)?;
    Ok(canonical.as_bytes() == recorded_bytes && &digest == recorded_digest)
}

#[derive(Debug, Eq, PartialEq)]
pub enum BindingChange<'a> {
    Added(&'a str),
    Removed(&'a str),
    Changed(&'a str),
}

/// Compare compiled coverage revisions in policy-ID order. A change captures
/// a different declaration or evaluator binding at rest, independent of input
/// ordering. Semantic differential tests still need concrete evaluator results.
pub fn compare<'a>(before: &[Binding<'a>], after: &[Binding<'a>]) -> Vec<BindingChange<'a>> {
    use std::collections::BTreeMap;

    let mut pairs = BTreeMap::new();
    for binding in before {
        pairs.insert(binding.policy_id, (Some(binding), None));
    }
    for binding in after {
        pairs.entry(binding.policy_id).or_insert((None, None)).1 = Some(binding);
    }
    pairs
        .into_iter()
        .filter_map(|(id, (before, after))| match (before, after) {
            (Some(previous), Some(current)) if previous != current => {
                Some(BindingChange::Changed(id))
            }
            (None, Some(_)) => Some(BindingChange::Added(id)),
            (Some(_), None) => Some(BindingChange::Removed(id)),
            _ => None,
        })
        .collect()
}
