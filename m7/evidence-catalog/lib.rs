//! Isolated M7 content-addressed evidence and advisory retrieval.

#![forbid(unsafe_code)]

use std::collections::btree_map::Entry;
use std::collections::{BTreeMap, BTreeSet};
use writ_kernel::{
    ids,
    json::{self, Digest},
    time::Timestamp,
};

#[cfg(unix)]
mod durable;
mod generations;
mod index;
#[cfg(all(unix, feature = "promotion"))]
pub use durable::PromotionCatalog;
#[cfg(unix)]
pub use durable::{
    BrowseItem, BrowsePage, DurableCatalog, DurableError, ReadLimits, ReadPin, ScopedReader,
    Snapshot,
};
pub use generations::GenerationError;
pub use index::{ActiveLexicalIndex, RetrievalInspection, SourceWindows};

pub const CONTRACT: &str = "writ-evidence-catalog-fixture/1";

const MAX_QUERY_BYTES: usize = 256;
const MAX_SOURCE_REF_BYTES: usize = 4096;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Scope<'a> {
    pub tenant: &'a str,
    pub project: &'a str,
}

impl Scope<'_> {
    fn is_valid(self) -> bool {
        ids::is_id(self.tenant) && ids::is_id(self.project)
    }
}

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Observation {
    pub source_ref: String,
    pub observed_at_unix_secs: u64,
}

impl Observation {
    fn is_valid(&self) -> bool {
        !self.source_ref.trim().is_empty() && self.source_ref.len() <= MAX_SOURCE_REF_BYTES
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct Evidence {
    digest: Digest,
    payload: Vec<u8>,
    observations: BTreeSet<Observation>,
}

impl Evidence {
    pub fn digest(&self) -> &Digest {
        &self.digest
    }

    pub fn payload(&self) -> &[u8] {
        &self.payload
    }

    pub fn observations(&self) -> &BTreeSet<Observation> {
        &self.observations
    }

    fn has_valid_payload(&self) -> bool {
        Digest::of_bytes(self.payload()) == self.digest
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum CatalogError {
    InvalidScope,
    InvalidObservation,
    InvalidDigest,
    InvalidQuery,
    SizeLimit,
    Unavailable,
    Integrity,
}

/// Source membership retained in one scoped checkpoint, including inactive
/// generations. Shared bytes still have at least one other observation source.
pub struct SourceMember {
    pub origins: BTreeSet<String>,
    pub shared: bool,
    pub bytes: usize,
}

/// Ranked evidence for context only. Scores confer no authority.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AdvisoryMatch<'a> {
    pub evidence: &'a Evidence,
    pub matched_terms: usize,
    /// Sum of the matched distinct content terms’ scope-local weights.
    pub matched_weight: usize,
    /// First-stage BM25 score quantized to millionths before deterministic tie breaking.
    pub score_micros: u64,
}

type ProjectCatalog = BTreeMap<String, Evidence>;
type TenantCatalog = BTreeMap<String, ProjectCatalog>;

#[derive(Debug)]
pub struct Catalog {
    tenants: BTreeMap<String, TenantCatalog>,
    max_evidence_bytes: usize,
    generations: generations::Generations,
}

impl Catalog {
    /// Include other-source-only copies so multiple checkpoints can be merged without
    /// exposing payloads or evidence from another scope.
    pub fn source_members(
        &self,
        scope: Scope<'_>,
        sources: &BTreeSet<String>,
    ) -> Result<BTreeMap<String, SourceMember>, CatalogError> {
        if !scope.is_valid() || sources.is_empty() {
            return Err(CatalogError::InvalidScope);
        }
        let mut members = BTreeMap::new();
        if let Some(records) = self
            .tenants
            .get(scope.tenant)
            .and_then(|p| p.get(scope.project))
        {
            for (digest, evidence) in records {
                let mut origins = BTreeSet::new();
                let mut shared = false;
                for obs in evidence.observations() {
                    if sources.contains(&obs.source_ref) {
                        origins.insert(obs.source_ref.clone());
                    } else {
                        shared = true;
                    }
                }
                members.insert(
                    digest.clone(),
                    SourceMember {
                        origins,
                        shared,
                        bytes: evidence.payload.len(),
                    },
                );
            }
        }
        Ok(members)
    }

    pub fn new(max_evidence_bytes: usize) -> Self {
        Self {
            tenants: BTreeMap::new(),
            max_evidence_bytes,
            generations: generations::Generations::default(),
        }
    }

    pub fn record(
        &mut self,
        scope: Scope<'_>,
        payload: Vec<u8>,
        observation: Observation,
    ) -> Result<Digest, CatalogError> {
        if !scope.is_valid() {
            return Err(CatalogError::InvalidScope);
        }
        if !observation.is_valid() {
            return Err(CatalogError::InvalidObservation);
        }
        if payload.len() > self.max_evidence_bytes {
            return Err(CatalogError::SizeLimit);
        }

        let digest = Digest::of_bytes(&payload);
        let state = self
            .tenants
            .entry(scope.tenant.to_owned())
            .or_default()
            .entry(scope.project.to_owned())
            .or_default()
            .entry(digest.as_str().to_owned());
        match state {
            Entry::Vacant(entry) => {
                entry.insert(Evidence {
                    digest: digest.clone(),
                    payload,
                    observations: BTreeSet::from([observation]),
                });
            }
            Entry::Occupied(entry) => {
                let evidence = entry.into_mut();
                if evidence.payload != payload || evidence.digest != digest {
                    return Err(CatalogError::Integrity);
                }
                evidence.observations.insert(observation);
            }
        }
        Ok(digest)
    }

    fn project(&self, scope: Scope<'_>) -> Result<Option<&ProjectCatalog>, CatalogError> {
        if !scope.is_valid() {
            return Err(CatalogError::InvalidScope);
        }
        Ok(self
            .tenants
            .get(scope.tenant)
            .and_then(|tenant| tenant.get(scope.project)))
    }

    /// Resolve every digest within the caller's supplied scope or refuse the set.
    pub fn resolve_all(
        &self,
        scope: Scope<'_>,
        digests: &[&str],
    ) -> Result<Vec<&Evidence>, CatalogError> {
        let project = self.project(scope)?;
        digests
            .iter()
            .map(|digest| Self::resolve(project, digest))
            .collect()
    }

    fn resolve<'a>(
        project: Option<&'a ProjectCatalog>,
        expected: &str,
    ) -> Result<&'a Evidence, CatalogError> {
        if !ids::is_digest(expected) {
            return Err(CatalogError::InvalidDigest);
        }
        let evidence = project
            .and_then(|entries| entries.get(expected))
            .ok_or(CatalogError::Unavailable)?;
        if evidence.digest.as_str() != expected || !evidence.has_valid_payload() {
            return Err(CatalogError::Integrity);
        }
        Ok(evidence)
    }

    /// Serialize one retained source observation as a scoped Evidence 2.0 context record.
    /// The caller owns the record and task identifiers. An evaluator owns any later claim verdict.
    pub fn observation_document(
        &self,
        scope: Scope<'_>,
        digest: &str,
        observation: &Observation,
        evidence_id: &str,
        task_id: &str,
    ) -> Result<json::Value, CatalogError> {
        if !ids::is_id(evidence_id) || !ids::is_id(task_id) {
            return Err(CatalogError::InvalidObservation);
        }
        let evidence = Self::resolve(self.project(scope)?, digest)?;
        let recorded = evidence
            .observations
            .get(observation)
            .ok_or(CatalogError::Unavailable)?;
        let seconds = i64::try_from(recorded.observed_at_unix_secs)
            .map_err(|_| CatalogError::InvalidObservation)?;
        let epoch = Timestamp::parse_strict("1970-01-01T00:00:00Z")
            .ok_or(CatalogError::InvalidObservation)?;
        let last = Timestamp::parse_strict("9999-12-31T23:59:59Z")
            .ok_or(CatalogError::InvalidObservation)?;
        if seconds > last.unix_seconds() {
            return Err(CatalogError::InvalidObservation);
        }
        let observed = epoch.plus_seconds(seconds);
        Ok(json::obj([
            ("contract_version", json::s("2.0")),
            ("evidence_id", json::s(evidence_id)),
            ("task_id", json::s(task_id)),
            ("tenant_id", json::s(scope.tenant)),
            ("project_id", json::s(scope.project)),
            ("source_ref", json::s(&recorded.source_ref)),
            ("claim_ids", json::Value::Arr(Vec::new())),
            ("observed_at", json::s(&observed.to_string())),
            ("content_digest", json::s(evidence.digest.as_str())),
            ("verification_status", json::s("unverified")),
            ("stance", json::s("context")),
        ]))
    }

    /// Rank UTF-8 evidence in one project. An empty result supplies no context.
    /// The budget counts the original evidence bytes retained in the result.
    pub fn retrieve(
        &self,
        scope: Scope<'_>,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
    ) -> Result<Vec<AdvisoryMatch<'_>>, CatalogError> {
        let project = self.project(scope)?;
        rank(
            project.into_iter().flat_map(BTreeMap::values),
            query,
            max_matches,
            context_bytes,
        )
    }
}

fn rank<'a>(
    entries: impl IntoIterator<Item = &'a Evidence>,
    query: &str,
    max_matches: usize,
    context_bytes: usize,
) -> Result<Vec<AdvisoryMatch<'a>>, CatalogError> {
    if query.len() > MAX_QUERY_BYTES {
        return Err(CatalogError::InvalidQuery);
    }
    if max_matches == 0 || context_bytes == 0 {
        return Ok(Vec::new());
    }
    let query_terms = terms(query);
    if query_terms.is_empty() {
        return Ok(Vec::new());
    }
    // A one-shot scan only retains postings for these bounded query terms.
    let index = ActiveLexicalIndex::build(
        0,
        entries.into_iter().collect(),
        usize::MAX,
        Some(&query_terms),
    )?;
    index.retrieve(query, max_matches, context_bytes)
}

/// Content vocabulary shared by the installed ranker and offline comparisons.
pub fn lexical_tokens(text: &str) -> impl Iterator<Item = String> + '_ {
    text.split(|ch: char| !ch.is_alphanumeric())
        .filter(|part| !part.is_empty())
        .map(str::to_lowercase)
        .filter(|term| {
            !matches!(
                term.as_str(),
                "a" | "an"
                    | "and"
                    | "are"
                    | "as"
                    | "at"
                    | "be"
                    | "by"
                    | "can"
                    | "could"
                    | "did"
                    | "do"
                    | "does"
                    | "for"
                    | "from"
                    | "had"
                    | "has"
                    | "have"
                    | "how"
                    | "i"
                    | "in"
                    | "into"
                    | "is"
                    | "it"
                    | "its"
                    | "may"
                    | "of"
                    | "on"
                    | "or"
                    | "our"
                    | "should"
                    | "so"
                    | "than"
                    | "that"
                    | "the"
                    | "their"
                    | "them"
                    | "then"
                    | "there"
                    | "these"
                    | "they"
                    | "this"
                    | "to"
                    | "too"
                    | "use"
                    | "was"
                    | "we"
                    | "were"
                    | "what"
                    | "when"
                    | "where"
                    | "which"
                    | "who"
                    | "will"
                    | "with"
                    | "would"
                    | "you"
                    | "your"
            )
        })
}

fn terms(text: &str) -> BTreeSet<String> {
    lexical_tokens(text).collect()
}

#[cfg(test)]
mod tests;
