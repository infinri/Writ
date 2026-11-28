//! Isolated M6 manifest compilation and evaluator coverage.

#![forbid(unsafe_code)]

use std::collections::{BTreeMap, BTreeSet};
use writ_kernel::json::Digest;

pub mod coverage;
pub mod manifest;
pub mod registry;
pub mod waiver;

/// Version of the local compiler interface.
pub const CONTRACT: &str = "writ-rule-registry-fixture/1";

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Class {
    Authorization,
    Validation,
    Advisory,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FailurePosture {
    Deny,
    Unavailable,
    AbstainAdvisory,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Origin<'a> {
    Native,
    ReviewedImport { review_id: &'a str },
    UnreviewedImport,
}

/// The typed subset of PolicyManifest 2.0 used in the isolated compiler.
pub struct Manifest<'a> {
    pub id: &'a str,
    pub version: &'a str,
    pub owner: &'a str,
    pub tenant: &'a str,
    pub class: Class,
    pub action_kinds: &'a [&'a str],
    pub priority: i64,
    pub failure: FailurePosture,
    pub evaluator: &'a str,
    pub test_vectors: &'a [&'a str],
    pub origin: Origin<'a>,
}

/// Host-supplied fixture registration. The lookup key is the evaluator ID.
pub struct Registration<'a> {
    pub implementation_digest: Digest,
    pub enforcement_point: &'a str,
    pub class: Class,
    pub enforced_actions: BTreeSet<&'a str>,
    pub exercised_vectors: BTreeSet<&'a str>,
}

/// One validated rule-to-enforcer binding, ordered by policy ID in compiler output.
#[derive(Debug, PartialEq, Eq)]
pub struct Binding<'a> {
    pub policy_id: &'a str,
    pub version: &'a str,
    pub owner: &'a str,
    pub tenant: &'a str,
    pub class: Class,
    pub action_kinds: BTreeSet<&'a str>,
    pub priority: i64,
    pub failure: FailurePosture,
    pub origin: Origin<'a>,
    pub evaluator_id: &'a str,
    pub implementation_digest: Digest,
    pub enforcement_point: &'a str,
    pub test_vectors: BTreeSet<&'a str>,
}

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum CompileError<'a> {
    InvalidManifest(&'a str),
    DuplicatePolicyId(&'a str),
    UnreviewedImport(&'a str),
    AdvisoryRule(&'a str),
    MissingEvaluator(&'a str),
    InvalidEvaluator(&'a str),
    UnregisteredAction {
        policy_id: &'a str,
        action: &'a str,
    },
    UnverifiedVector {
        policy_id: &'a str,
        vector: &'a str,
    },
    AmbiguousPrecedence {
        first: &'a str,
        second: &'a str,
        action: &'a str,
    },
}

fn present(value: &str) -> bool {
    !value.trim().is_empty()
}

fn valid_policy_id(value: &str) -> bool {
    let mut bytes = value.bytes();
    matches!(bytes.next(), Some(byte) if byte.is_ascii_alphabetic())
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || b"_.-".contains(&byte))
}

/// Compile the whole set against trusted, test-owned enforcer registrations.
/// Advisory policy belongs to a separate registry.
pub fn compile<'a>(
    manifests: &[Manifest<'a>],
    registrations: &BTreeMap<&str, Registration<'a>>,
) -> Result<Vec<Binding<'a>>, Vec<CompileError<'a>>> {
    let mut issues = BTreeSet::new();
    let mut ids = BTreeSet::new();
    let mut slots: BTreeMap<_, BTreeSet<_>> = BTreeMap::new();
    let mut bindings = Vec::new();
    for manifest in manifests {
        let id = manifest.id;
        if !ids.insert(id) {
            issues.insert(CompileError::DuplicatePolicyId(id));
        }

        let actions: BTreeSet<_> = manifest.action_kinds.iter().copied().collect();
        let vectors: BTreeSet<_> = manifest.test_vectors.iter().copied().collect();
        if !valid_policy_id(id)
            || ![
                manifest.version,
                manifest.owner,
                manifest.tenant,
                manifest.evaluator,
            ]
            .into_iter()
            .all(present)
            || actions.is_empty()
            || actions.len() != manifest.action_kinds.len()
            || !actions.iter().all(|value| present(value))
            || vectors.is_empty()
            || vectors.len() != manifest.test_vectors.len()
            || !vectors.iter().all(|value| present(value))
            || (manifest.class != Class::Advisory
                && manifest.failure == FailurePosture::AbstainAdvisory)
        {
            issues.insert(CompileError::InvalidManifest(id));
        }
        match manifest.origin {
            Origin::UnreviewedImport => {
                issues.insert(CompileError::UnreviewedImport(id));
            }
            Origin::ReviewedImport { review_id } if !present(review_id) => {
                issues.insert(CompileError::UnreviewedImport(id));
            }
            _ => {}
        }
        if manifest.class == Class::Advisory {
            issues.insert(CompileError::AdvisoryRule(id));
            continue;
        }
        for action in &actions {
            slots
                .entry((manifest.tenant, manifest.class, manifest.priority, *action))
                .or_default()
                .insert(id);
        }

        let Some(registration) = registrations.get(manifest.evaluator) else {
            issues.insert(CompileError::MissingEvaluator(id));
            continue;
        };
        if registration.class != manifest.class || !present(registration.enforcement_point) {
            issues.insert(CompileError::InvalidEvaluator(id));
        }
        for action in actions.difference(&registration.enforced_actions) {
            issues.insert(CompileError::UnregisteredAction {
                policy_id: id,
                action,
            });
        }
        for vector in vectors.difference(&registration.exercised_vectors) {
            issues.insert(CompileError::UnverifiedVector {
                policy_id: id,
                vector,
            });
        }

        bindings.push(Binding {
            policy_id: id,
            version: manifest.version,
            owner: manifest.owner,
            tenant: manifest.tenant,
            class: manifest.class,
            action_kinds: actions,
            priority: manifest.priority,
            failure: manifest.failure,
            origin: manifest.origin,
            evaluator_id: manifest.evaluator,
            implementation_digest: registration.implementation_digest.clone(),
            enforcement_point: registration.enforcement_point,
            test_vectors: vectors,
        });
    }

    for ((_, _, _, action), ids) in slots {
        let mut ids = ids.into_iter();
        if let Some(first) = ids.next() {
            for second in ids {
                issues.insert(CompileError::AmbiguousPrecedence {
                    first,
                    second,
                    action,
                });
            }
        }
    }
    if !issues.is_empty() {
        return Err(issues.into_iter().collect());
    }
    bindings.sort_by_key(|binding| binding.policy_id);
    Ok(bindings)
}

#[cfg(test)]
mod tests;
