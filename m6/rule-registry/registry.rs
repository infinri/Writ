//! Draft registry history over validated M3 evaluator documents.

use std::collections::BTreeMap;
use writ_broker::{
    contracts::{ContractError, RegistryEntry},
    evaluator_rubric::{RubricBinding, RubricEligibility, RubricError},
};
use writ_kernel::{json::Value, time::Timestamp};

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct EvaluatorKey<'a> {
    pub tenant: &'a str,
    pub project: &'a str,
    pub evaluator: &'a str,
    pub version: &'a str,
}

type StoredKey = (String, String, String, String);

impl EvaluatorKey<'_> {
    fn owned(self) -> StoredKey {
        (
            self.tenant.into(),
            self.project.into(),
            self.evaluator.into(),
            self.version.into(),
        )
    }
}

#[derive(Debug)]
pub enum RegistryError {
    InvalidEntry(ContractError),
    RevisionConflict,
    UnknownRevision,
    DuplicateVersion,
    MissingVersion,
    RevokedVersion,
    RevocationBinding,
    FutureEntry,
}

/// Draft-only compare-and-set model. Valid M3 document shape is the sole input
/// guarantee. This history carries no publication or enforcement authority.
#[derive(Default)]
pub struct DraftRegistry {
    revision: u64,
    versions: BTreeMap<StoredKey, VersionHistory>,
    history: Vec<RegistryEntry>,
}

struct VersionHistory {
    publication: usize,
    revocation: Option<usize>,
}

fn field<'a>(value: &'a Value, key: &str) -> &'a str {
    value
        .get(key)
        .and_then(Value::as_str)
        .expect("validated M3 registry field")
}

fn event_time(value: &Value, key: &str) -> Timestamp {
    Timestamp::parse_strict(field(value, key)).expect("validated M3 registry time")
}

impl DraftRegistry {
    pub fn revision(&self) -> u64 {
        self.revision
    }

    pub fn history(&self) -> &[RegistryEntry] {
        &self.history
    }

    pub fn active(&self, key: EvaluatorKey<'_>) -> Option<&RegistryEntry> {
        self.versions
            .get(&key.owned())
            .filter(|history| history.revocation.is_none())
            .map(|history| &self.history[history.publication])
    }

    /// Reconstruct an exact draft revision for audit or output comparison.
    /// Current consumers should use the current active view above.
    pub fn active_at_revision(
        &self,
        key: EvaluatorKey<'_>,
        revision: u64,
    ) -> Result<Option<&RegistryEntry>, RegistryError> {
        let count = usize::try_from(revision)
            .ok()
            .filter(|count| *count <= self.history.len())
            .ok_or(RegistryError::UnknownRevision)?;
        Ok(self
            .versions
            .get(&key.owned())
            .filter(|history| {
                history.publication < count
                    && history
                        .revocation
                        .is_none_or(|revocation| revocation >= count)
            })
            .map(|history| &self.history[history.publication]))
    }

    /// Rebuild a candidate from its ordered event documents. A gap, changed
    /// revocation binding, or other rejected event invalidates the whole replay.
    pub fn replay<'a>(
        documents: impl IntoIterator<Item = &'a Value>,
        now: Timestamp,
    ) -> Result<Self, RegistryError> {
        let mut registry = Self::default();
        for document in documents {
            registry.apply(registry.revision(), document, now)?;
        }
        Ok(registry)
    }

    /// Inspect a proposed pack rubric against the current exact-version entry.
    /// Eligibility remains fixture metadata and supplies no acceptance evidence.
    pub fn check_rubric(
        &self,
        tenant: &str,
        project: &str,
        proposal: &Value,
    ) -> Result<RubricEligibility, RubricError> {
        let binding = RubricBinding::validate(proposal)?;
        let version = field(proposal, "evaluator_version");
        binding.check(tenant, project, |tenant, project, evaluator| {
            let key = EvaluatorKey {
                tenant,
                project,
                evaluator,
                version,
            };
            Ok(self.versions.get(&key.owned()).map(|history| {
                self.history[history.revocation.unwrap_or(history.publication)].clone()
            }))
        })
    }

    pub fn apply(
        &mut self,
        expected_revision: u64,
        document: &Value,
        now: Timestamp,
    ) -> Result<(), RegistryError> {
        let entry = RegistryEntry::validate(document).map_err(RegistryError::InvalidEntry)?;
        let document = entry.as_value();
        let revision = document
            .get("registry_revision")
            .and_then(Value::as_int)
            .and_then(|revision| u64::try_from(revision).ok());
        let next = expected_revision
            .checked_add(1)
            .filter(|next| Some(*next) == revision && expected_revision == self.revision)
            .ok_or(RegistryError::RevisionConflict)?;

        let scope = document.get("scope").expect("validated M3 scope");
        let key = EvaluatorKey {
            tenant: field(scope, "tenant_id"),
            project: field(scope, "project_id"),
            evaluator: field(document, "evaluator_id"),
            version: field(document, "evaluator_version"),
        }
        .owned();
        if event_time(document, "published_at") > now {
            return Err(RegistryError::FutureEntry);
        }
        let index = self.history.len();
        match (field(document, "status"), self.versions.get_mut(&key)) {
            ("active", None) => {
                self.versions.insert(
                    key,
                    VersionHistory {
                        publication: index,
                        revocation: None,
                    },
                );
            }
            ("active", Some(_)) => return Err(RegistryError::DuplicateVersion),
            (_, None) => return Err(RegistryError::MissingVersion),
            (_, Some(history)) => {
                if history.revocation.is_some() {
                    return Err(RegistryError::RevokedVersion);
                }
                if event_time(document, "revoked_at") > now {
                    return Err(RegistryError::FutureEntry);
                }
                let previous = self.history[history.publication].as_value();
                if document
                    .without("status")
                    .without("registry_revision")
                    .without("revoked_at")
                    != previous.without("status").without("registry_revision")
                {
                    return Err(RegistryError::RevocationBinding);
                }
                history.revocation = Some(index);
            }
        }
        self.history.push(entry);
        self.revision = next;
        Ok(())
    }
}
