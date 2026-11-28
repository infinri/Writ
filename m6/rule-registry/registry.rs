//! Draft registry history over validated M3 evaluator documents.

use std::collections::BTreeMap;
use writ_broker::contracts::{ContractError, RegistryEntry};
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
    current: BTreeMap<StoredKey, usize>,
    history: Vec<RegistryEntry>,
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
        self.current
            .get(&key.owned())
            .map(|index| &self.history[*index])
            .filter(|entry| field(entry.as_value(), "status") == "active")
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
        match (field(document, "status"), self.current.get(&key)) {
            ("active", None) => {}
            ("active", Some(_)) => return Err(RegistryError::DuplicateVersion),
            (_, None) => return Err(RegistryError::MissingVersion),
            (_, Some(index)) => {
                let previous = self.history[*index].as_value();
                if field(previous, "status") == "revoked" {
                    return Err(RegistryError::RevokedVersion);
                }
                if event_time(document, "revoked_at") > now {
                    return Err(RegistryError::FutureEntry);
                }
                if document
                    .without("status")
                    .without("registry_revision")
                    .without("revoked_at")
                    != previous.without("status").without("registry_revision")
                {
                    return Err(RegistryError::RevocationBinding);
                }
            }
        }

        self.current.insert(key, self.history.len());
        self.history.push(entry);
        self.revision = next;
        Ok(())
    }
}
