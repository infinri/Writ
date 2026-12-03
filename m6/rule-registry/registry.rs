//! Draft registry history over validated M3 evaluator documents.

use std::collections::BTreeMap;
use writ_broker::{
    contracts::{ContractError, RegistryEntry},
    evaluator_rubric::{RubricBinding, RubricEligibility, RubricError},
};
use writ_kernel::{
    ids::is_id,
    json::{self, CanonicalError, Digest, Value},
    time::Timestamp,
};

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
    InvalidHistoryRange,
    InvalidHistoryEncoding(CanonicalError),
    HistoryDigestMismatch,
    DuplicateVersion,
    MissingVersion,
    RevokedVersion,
    RevocationBinding,
    FutureEntry,
    InvalidRubric(RubricError),
}

/// Draft-only compare-and-set model. Valid M3 document shape is the sole input
/// guarantee. This history carries no publication or enforcement authority.
#[derive(Default)]
pub struct DraftRegistry {
    revision: u64,
    versions: BTreeMap<StoredKey, VersionHistory>,
    history: Vec<RegistryEntry>,
    scoped_events: BTreeMap<(String, String), Vec<usize>>,
}

pub struct HistoryPage<'a> {
    pub through_revision: u64,
    pub entries: Vec<&'a RegistryEntry>,
    pub next_after_revision: Option<u64>,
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

    /// Discover whether an exact proposed document occupies its expected
    /// revision after a lost acknowledgement.
    pub fn confirms_event(
        &self,
        expected_previous_revision: u64,
        document: &Value,
    ) -> Result<bool, RegistryError> {
        let candidate = RegistryEntry::validate(document).map_err(RegistryError::InvalidEntry)?;
        Ok(usize::try_from(expected_previous_revision)
            .ok()
            .and_then(|index| self.history.get(index))
            .is_some_and(|committed| committed.as_value() == candidate.as_value()))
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

    /// Read one project's immutable history through a pinned global revision.
    /// Continue with the same scope and upper revision. A continuation must
    /// identify an event of the requested scope and stay inside that prefix.
    pub fn history_page(
        &self,
        tenant: &str,
        project: &str,
        through_revision: u64,
        after_revision: u64,
        limit: usize,
    ) -> Result<HistoryPage<'_>, RegistryError> {
        if !is_id(tenant) || !is_id(project) || !(1..=64).contains(&limit) {
            return Err(RegistryError::InvalidHistoryRange);
        }
        let through = usize::try_from(through_revision)
            .ok()
            .filter(|count| *count <= self.history.len())
            .ok_or(RegistryError::UnknownRevision)?;
        let after = usize::try_from(after_revision)
            .ok()
            .filter(|count| *count <= through)
            .ok_or(RegistryError::InvalidHistoryRange)?;
        let events = self
            .scoped_events
            .get(&(tenant.into(), project.into()))
            .map_or(&[][..], Vec::as_slice);
        let start = if after == 0 {
            0
        } else {
            events
                .binary_search(&(after - 1))
                .map_err(|_| RegistryError::InvalidHistoryRange)?
                + 1
        };
        let end = events.partition_point(|index| *index < through);
        let stop = end.min(start + limit);
        let indexes = &events[start..stop];
        Ok(HistoryPage {
            through_revision,
            entries: indexes.iter().map(|index| &self.history[*index]).collect(),
            next_after_revision: (stop < end).then(|| (events[stop - 1] + 1) as u64),
        })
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

    /// Commit to the complete ordered history through an independently selected
    /// review revision. The global draft revision includes every scope.
    pub fn history_digest(&self, through_revision: u64) -> Result<Digest, RegistryError> {
        let count = usize::try_from(through_revision)
            .ok()
            .filter(|count| *count <= self.history.len())
            .ok_or(RegistryError::UnknownRevision)?;
        let document = json::obj([
            ("contract", json::s("writ-evaluator-draft-history/1")),
            (
                "entries",
                Value::Arr(
                    self.history[..count]
                        .iter()
                        .map(|entry| entry.as_value().clone())
                        .collect(),
                ),
            ),
        ]);
        let canonical =
            json::canonical(&document).map_err(RegistryError::InvalidHistoryEncoding)?;
        Ok(Digest::of_bytes(canonical.as_bytes()))
    }

    /// Replay exactly the ordered history covered by a separately reviewed
    /// digest. The validated candidate is returned only after the digest check.
    pub fn replay_verified<'a>(
        documents: impl IntoIterator<Item = &'a Value>,
        now: Timestamp,
        expected_digest: &Digest,
    ) -> Result<Self, RegistryError> {
        let registry = Self::replay(documents, now)?;
        if &registry.history_digest(registry.revision())? != expected_digest {
            return Err(RegistryError::HistoryDigestMismatch);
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
        self.check_rubric_in_prefix(tenant, project, proposal, self.history.len())
    }

    /// Inspect draft eligibility as it stood at a pinned global revision.
    /// Historical results are for audit and never supply acceptance evidence.
    pub fn check_rubric_at_revision(
        &self,
        tenant: &str,
        project: &str,
        proposal: &Value,
        through_revision: u64,
    ) -> Result<RubricEligibility, RegistryError> {
        let count = usize::try_from(through_revision)
            .ok()
            .filter(|count| *count <= self.history.len())
            .ok_or(RegistryError::UnknownRevision)?;
        self.check_rubric_in_prefix(tenant, project, proposal, count)
            .map_err(RegistryError::InvalidRubric)
    }

    fn check_rubric_in_prefix(
        &self,
        tenant: &str,
        project: &str,
        proposal: &Value,
        count: usize,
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
            Ok(self
                .versions
                .get(&key.owned())
                .filter(|history| history.publication < count)
                .map(|history| {
                    let index = history
                        .revocation
                        .filter(|revocation| *revocation < count)
                        .unwrap_or(history.publication);
                    self.history[index].clone()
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
        let tenant = field(scope, "tenant_id");
        let project = field(scope, "project_id");
        let key = EvaluatorKey {
            tenant,
            project,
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
        self.scoped_events
            .entry((tenant.into(), project.into()))
            .or_default()
            .push(index);
        self.history.push(entry);
        self.revision = next;
        Ok(())
    }
}
