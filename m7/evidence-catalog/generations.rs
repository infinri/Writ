use super::{rank, AdvisoryMatch, Catalog, CatalogError, Scope};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, PartialEq, Eq)]
pub enum GenerationError {
    Catalog(CatalogError),
    StaleActiveRevision,
    UnknownRevision,
    DuplicateDigest,
    ActiveRevision,
    RevisionExhausted,
}

impl From<CatalogError> for GenerationError {
    fn from(error: CatalogError) -> Self {
        Self::Catalog(error)
    }
}

#[derive(Debug, Default)]
pub(super) struct Generations(pub(super) BTreeMap<(String, String), History>);

#[derive(Debug, Default)]
pub(super) struct History {
    pub(super) active: Option<u64>,
    pub(super) manifests: BTreeMap<u64, Vec<String>>,
}

impl Generations {
    fn get(&self, scope: Scope<'_>) -> Result<Option<&History>, CatalogError> {
        if !scope.is_valid() {
            return Err(CatalogError::InvalidScope);
        }
        Ok(self
            .0
            .get(&(scope.tenant.to_owned(), scope.project.to_owned())))
    }

    fn history_mut(&mut self, scope: Scope<'_>) -> &mut History {
        self.0
            .entry((scope.tenant.to_owned(), scope.project.to_owned()))
            .or_default()
    }
}

impl Catalog {
    /// Remove unpinned evidence whose observations all predate the cutoff.
    pub fn expire_unpinned(
        &mut self,
        scope: Scope<'_>,
        cutoff_unix_secs: u64,
    ) -> Result<usize, CatalogError> {
        let pinned: BTreeSet<_> = self
            .generations
            .get(scope)?
            .into_iter()
            .flat_map(|history| history.manifests.values().flatten())
            .map(String::as_str)
            .collect();
        let Some(tenant) = self.tenants.get_mut(scope.tenant) else {
            return Ok(0);
        };
        let Some(project) = tenant.get_mut(scope.project) else {
            return Ok(0);
        };
        let before = project.len();
        project.retain(|digest, evidence| {
            pinned.contains(digest.as_str())
                || evidence
                    .observations()
                    .iter()
                    .any(|observation| observation.observed_at_unix_secs >= cutoff_unix_secs)
        });
        let remaining = project.len();
        if remaining == 0 {
            tenant.remove(scope.project);
            if tenant.is_empty() {
                self.tenants.remove(scope.tenant);
            }
        }
        Ok(before - remaining)
    }

    pub fn active_revision(&self, scope: Scope<'_>) -> Result<Option<u64>, GenerationError> {
        Ok(self
            .generations
            .get(scope)?
            .and_then(|history| history.active))
    }

    /// Activate an exact set of scope-local digests. Empty membership is a valid refresh.
    pub fn refresh_generation(
        &mut self,
        scope: Scope<'_>,
        expected_active: Option<u64>,
        digests: &[&str],
    ) -> Result<u64, GenerationError> {
        if self.active_revision(scope)? != expected_active {
            return Err(GenerationError::StaleActiveRevision);
        }
        let next = expected_active
            .unwrap_or(0)
            .checked_add(1)
            .ok_or(GenerationError::RevisionExhausted)?;
        let ordered: BTreeSet<_> = digests.iter().copied().collect();
        if ordered.len() != digests.len() {
            return Err(GenerationError::DuplicateDigest);
        }
        self.resolve_all(scope, digests)?;
        let history = self.generations.history_mut(scope);
        history
            .manifests
            .insert(next, ordered.into_iter().map(str::to_owned).collect());
        history.active = Some(next);
        Ok(next)
    }

    /// Restore prior membership under a new revision. Revisions never move backwards.
    pub fn rollback_generation(
        &mut self,
        scope: Scope<'_>,
        expected_active: u64,
        restore_revision: u64,
    ) -> Result<u64, GenerationError> {
        if self.active_revision(scope)? != Some(expected_active) {
            return Err(GenerationError::StaleActiveRevision);
        }
        if expected_active == restore_revision {
            return Err(GenerationError::ActiveRevision);
        }
        let manifest = self.manifest(scope, restore_revision)?.to_vec();
        let references: Vec<_> = manifest.iter().map(String::as_str).collect();
        self.refresh_generation(scope, Some(expected_active), &references)
    }

    /// Drop a retained inactive membership snapshot. Digest resolution still uses the immutable catalog.
    pub fn retire_generation(
        &mut self,
        scope: Scope<'_>,
        expected_active: u64,
        retired_revision: u64,
    ) -> Result<(), GenerationError> {
        if self.active_revision(scope)? != Some(expected_active) {
            return Err(GenerationError::StaleActiveRevision);
        }
        if expected_active == retired_revision {
            return Err(GenerationError::ActiveRevision);
        }
        self.generations
            .history_mut(scope)
            .manifests
            .remove(&retired_revision)
            .map(|_| ())
            .ok_or(GenerationError::UnknownRevision)
    }

    pub fn manifest(&self, scope: Scope<'_>, revision: u64) -> Result<&[String], GenerationError> {
        self.generations
            .get(scope)?
            .and_then(|history| history.manifests.get(&revision))
            .map(Vec::as_slice)
            .ok_or(GenerationError::UnknownRevision)
    }

    /// Return the pinned membership revision with ranked results so callers can attribute abstentions too.
    pub fn retrieve_active(
        &self,
        scope: Scope<'_>,
        query: &str,
        max_matches: usize,
        context_bytes: usize,
    ) -> Result<(u64, Vec<AdvisoryMatch<'_>>), GenerationError> {
        let (revision, entries) = self.active_evidence(scope)?;
        let matches = rank(entries, query, max_matches, context_bytes)?;
        Ok((revision, matches))
    }

    pub(super) fn active_evidence(
        &self,
        scope: Scope<'_>,
    ) -> Result<(u64, Vec<&super::Evidence>), GenerationError> {
        let revision = self
            .active_revision(scope)?
            .ok_or(GenerationError::UnknownRevision)?;
        let digests: Vec<_> = self
            .manifest(scope, revision)?
            .iter()
            .map(String::as_str)
            .collect();
        let entries = self.resolve_all(scope, &digests)?;
        Ok((revision, entries))
    }
}
