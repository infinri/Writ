//! Local checkpoint store. The caller supplies a private, trusted directory.

use super::{
    ActiveLexicalIndex, AdvisoryMatch, Catalog, CatalogError, Digest, GenerationError, Observation,
    Scope,
};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

mod codec;
mod import;
#[cfg(feature = "promotion")]
mod promotion;
#[cfg(feature = "promotion")]
pub use promotion::PromotionCatalog;

const CHECKPOINT: &str = "catalog.checkpoint";
const STAGING: &str = "catalog.staging";
const LOCK: &str = "catalog.lock";

#[derive(Debug)]
pub enum DurableError {
    Io(io::Error),
    AlreadyInitialized,
    StaleRevision {
        current: u64,
    },
    CheckpointMismatch {
        revision: u64,
    },
    RevisionExhausted,
    InvalidCheckpoint,
    CheckpointLimit,
    CommitUncertain {
        revision: u64,
        checkpoint_digest: Digest,
        source: io::Error,
    },
    Catalog(CatalogError),
    Generation(GenerationError),
}

impl From<io::Error> for DurableError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

#[derive(Debug)]
pub struct Snapshot {
    revision: u64,
    checkpoint_digest: Digest,
    catalog: Catalog,
}

impl Snapshot {
    pub fn revision(&self) -> u64 {
        self.revision
    }

    /// Digest of the verified checkpoint contents preceding the checksum.
    pub fn checkpoint_digest(&self) -> &Digest {
        &self.checkpoint_digest
    }

    pub fn catalog(&self) -> &Catalog {
        &self.catalog
    }

    /// Build the replacement bytes for this exact, already verified checkpoint.
    /// The caller owns any later installation. No published slot is touched.
    pub fn prepare_source_erasure(
        self,
        scope: Scope<'_>,
        origins: &std::collections::BTreeSet<String>,
    ) -> Result<Option<(Vec<u8>, Digest)>, DurableError> {
        self.prepare_erasure_checkpoint(scope, origins, false)
    }

    /// The selected publication needs an ordered successor even when all the
    /// identified content lives in staged catalogs. Keep the same active
    /// membership in that case and advance its generation exactly once.
    pub fn prepare_erasure_checkpoint(
        mut self,
        scope: Scope<'_>,
        origins: &std::collections::BTreeSet<String>,
        advance_selected: bool,
    ) -> Result<Option<(Vec<u8>, Digest)>, DurableError> {
        if origins.is_empty() || !scope.is_valid() {
            return Err(DurableError::InvalidCheckpoint);
        }
        let catalog = &mut self.catalog;
        let mut changed = false;
        let mut removed = std::collections::BTreeSet::new();
        if let Some(projects) = catalog.tenants.get_mut(scope.tenant) {
            if let Some(records) = projects.get_mut(scope.project) {
                records.retain(|id, record| {
                    let count = record.observations.len();
                    record
                        .observations
                        .retain(|obs| !origins.contains(&obs.source_ref));
                    changed |= count != record.observations.len();
                    if record.observations.is_empty() {
                        removed.insert(id.clone());
                        false
                    } else {
                        true
                    }
                });
                if records.is_empty() {
                    projects.remove(scope.project);
                }
            }
            if projects.is_empty() {
                catalog.tenants.remove(scope.tenant);
            }
        }
        if !changed && !advance_selected {
            return Ok(None);
        }
        let history = catalog
            .generations
            .0
            .get_mut(&(scope.tenant.into(), scope.project.into()))
            .ok_or(DurableError::InvalidCheckpoint)?;
        let old = history.active.ok_or(DurableError::InvalidCheckpoint)?;
        let next = old.checked_add(1).ok_or(DurableError::RevisionExhausted)?;
        let mut active = history
            .manifests
            .get(&old)
            .ok_or(DurableError::InvalidCheckpoint)?
            .clone();
        active.retain(|id| !removed.contains(id));
        // Retire any rollback manifest whose exact membership cannot survive.
        history
            .manifests
            .retain(|_, members| !members.iter().any(|id| removed.contains(id)));
        history.manifests.insert(next, active);
        history.active = Some(next);
        codec::encode(
            self.revision
                .checked_add(1)
                .ok_or(DurableError::RevisionExhausted)?,
            catalog,
        )
        .map(Some)
    }
}

/// Independently retained checkpoint and scoped generation for a read session.
#[derive(Clone, Copy)]
pub struct ReadPin<'a, D = &'a Digest> {
    pub checkpoint_revision: u64,
    pub checkpoint_digest: D,
    pub scope: Scope<'a>,
    pub generation: u64,
}

impl<'a> From<ReadPin<'a>> for ReadPin<'a, &'a str> {
    fn from(pin: ReadPin<'a>) -> Self {
        Self {
            checkpoint_revision: pin.checkpoint_revision,
            checkpoint_digest: pin.checkpoint_digest.as_str(),
            scope: pin.scope,
            generation: pin.generation,
        }
    }
}

/// Resource ceilings set by the trusted caller before it accepts query text.
#[derive(Clone, Copy)]
pub struct ReadLimits {
    pub max_postings: usize,
    pub max_matches: usize,
    pub context_bytes: usize,
}

/// Only advisory retrieval is exposed to the query handler. Its index, scope
/// and payload budgets stay fixed throughout the pinned read session.
pub struct ScopedReader<'a> {
    index: ActiveLexicalIndex<'a>,
    limits: ReadLimits,
    windows: Option<&'a super::SourceWindows>,
}

/// Bounded browsing result from the same admitted lexical generation as search.
pub struct BrowseItem<'a> {
    pub digest: &'a Digest,
    pub payload_bytes: usize,
    pub excerpt: Option<&'a str>,
    pub source: &'a super::Observation,
}
pub struct BrowsePage<'a> {
    pub items: Vec<BrowseItem<'a>>,
    pub next_after: Option<&'a Digest>,
}

impl<'a> ScopedReader<'a> {
    pub const MAX_QUERY_BYTES: usize = super::MAX_QUERY_BYTES;

    pub fn retrieve(&self, query: &str) -> Result<Vec<AdvisoryMatch<'a>>, CatalogError> {
        self.index
            .retrieve(query, self.limits.max_matches, self.limits.context_bytes)
    }

    /// Browse selected identities with bounded text excerpts and one admissible
    /// source observation. The page count and total text use the query budgets.
    pub fn browse(
        &self,
        after: Option<&str>,
        limit: usize,
    ) -> Result<BrowsePage<'a>, CatalogError> {
        if limit > self.limits.max_matches {
            return Err(CatalogError::InvalidQuery);
        }
        let (records, more) = self.index.page(after, limit)?;
        let mut remaining = self.limits.context_bytes;
        let mut items = Vec::with_capacity(records.len());
        for &record in records {
            let source = record
                .observations()
                .iter()
                .find(|obs| self.windows.is_none_or(|windows| windows.admits(obs)))
                .ok_or(CatalogError::Integrity)?;
            let payload = record.payload();
            let excerpt = std::str::from_utf8(payload).ok().map(|text| {
                let end = text.floor_char_boundary(text.len().min(512).min(remaining));
                remaining -= end;
                &text[..end]
            });
            items.push(BrowseItem {
                digest: record.digest(),
                payload_bytes: payload.len(),
                excerpt,
                source,
            });
        }
        let next_after = if more {
            items.last().map(|item| item.digest)
        } else {
            None
        };
        Ok(BrowsePage { items, next_after })
    }

    /// Document count and term-document entries in the actual selected index.
    pub fn index_size(&self) -> (usize, usize) {
        self.index.size()
    }

    /// Return checked bytes only for this source occurrence in the selected
    /// generation and admission window. Also enforce the reader's byte budget.
    pub fn selected_payload(
        &self,
        digest: &str,
        source: &str,
        at: u64,
    ) -> Result<&'a [u8], CatalogError> {
        if !self
            .selected_observations(digest)?
            .any(|o| o.source_ref == source && o.observed_at_unix_secs == at)
        {
            return Err(CatalogError::Unavailable);
        }
        let payload = self.index.selected_document(digest)?.payload();
        if payload.len() > self.limits.context_bytes {
            return Err(CatalogError::SizeLimit);
        }
        Ok(payload)
    }

    pub fn selected_observations(
        &self,
        digest: &str,
    ) -> Result<impl Iterator<Item = &'a Observation> + 'a, CatalogError> {
        let windows = self.windows;
        Ok(self
            .index
            .selected_document(digest)?
            .observations()
            .iter()
            .filter(move |obs| windows.is_none_or(|w| w.admits(obs))))
    }

    pub fn inspect_candidates(
        &self,
        query: &str,
        after: Option<&str>,
        limit: usize,
    ) -> Result<super::RetrievalInspection<'a>, CatalogError> {
        self.index.inspect_page(
            query,
            self.limits.max_matches,
            self.limits.context_bytes,
            Some((after, limit)),
        )
    }

    /// Explain the result using only this reader's scope, generation and budgets.
    pub fn inspect(&self, query: &str) -> Result<super::RetrievalInspection<'a>, CatalogError> {
        self.index
            .inspect(query, self.limits.max_matches, self.limits.context_bytes)
    }
}

pub struct DurableCatalog {
    directory: PathBuf,
}

impl DurableCatalog {
    /// Initialize an empty checkpoint in an existing directory.
    pub fn create(directory: &Path, max_evidence_bytes: usize) -> Result<Self, DurableError> {
        let store = Self::at(directory)?;
        let _lock = store.lock()?;
        if store.directory.join(CHECKPOINT).try_exists()? {
            return Err(DurableError::AlreadyInitialized);
        }
        store.publish(0, &Catalog::new(max_evidence_bytes))?;
        Ok(store)
    }

    pub fn open(directory: &Path) -> Result<Self, DurableError> {
        let store = Self::at(directory)?;
        store.snapshot()?;
        Ok(store)
    }

    /// All scoped evidence and generation reads use one verified checkpoint.
    pub fn snapshot(&self) -> Result<Snapshot, DurableError> {
        let mut budget = codec::MAX_BYTES;
        Self::snapshot_with_budget(&self.directory, &mut budget)
    }

    /// Keep the existing storage-owner lock pinned while the caller verifies a
    /// multi-store readback. Refuse busy writers without delaying their work.
    pub fn fenced_snapshot_with_budget(
        directory: &Path,
        remaining: &mut u64,
    ) -> Result<(File, Snapshot), DurableError> {
        let lock = File::open(directory.join(LOCK))?;
        lock.try_lock_shared().map_err(io::Error::from)?;
        let snapshot = Self::snapshot_with_budget(directory, remaining)?;
        Ok((lock, snapshot))
    }

    /// Read one checkpoint from a caller's cumulative encoded-byte budget.
    /// Charge the bytes actually read from the same file handle used to decode.
    pub fn snapshot_with_budget(
        directory: &Path,
        remaining: &mut u64,
    ) -> Result<Snapshot, DurableError> {
        let file = File::open(directory.join(CHECKPOINT))?;
        let limit = (*remaining).min(codec::MAX_BYTES);
        if file.metadata()?.len() > limit {
            return Err(DurableError::CheckpointLimit);
        }
        let mut bytes = Vec::new();
        file.take(limit + 1).read_to_end(&mut bytes)?;
        let size = bytes.len() as u64;
        if size > limit {
            return Err(DurableError::CheckpointLimit);
        }
        *remaining -= size;
        codec::decode(&bytes)
    }

    /// Open a read snapshot matching the caller's retained checkpoint identity.
    ///
    /// The snapshot can serve multiple advisory queries from a single verified
    /// generation even while a writer publishes a newer checkpoint.
    pub fn snapshot_at(
        &self,
        expected_revision: u64,
        expected_digest: &Digest,
    ) -> Result<Snapshot, DurableError> {
        self.snapshot_at_digest(expected_revision, expected_digest.as_str())
    }

    fn snapshot_at_digest(
        &self,
        expected_revision: u64,
        expected_digest: &str,
    ) -> Result<Snapshot, DurableError> {
        if !writ_kernel::ids::is_digest(expected_digest) {
            return Err(DurableError::Catalog(CatalogError::InvalidDigest));
        }
        let snapshot = self.snapshot()?;
        if snapshot.revision != expected_revision {
            return Err(DurableError::StaleRevision {
                current: snapshot.revision,
            });
        }
        if snapshot.checkpoint_digest.as_str() != expected_digest {
            return Err(DurableError::CheckpointMismatch {
                revision: snapshot.revision,
            });
        }
        Ok(snapshot)
    }

    /// Serve local reads from an existing directory without opening a writer
    /// or creating a lock file. The caller supplies the authorized scope and
    /// retained identities. A reload is a new call with a fresh pin.
    pub fn with_scoped_reader<'a, T>(
        directory: &Path,
        pin: impl Into<ReadPin<'a, &'a str>>,
        limits: ReadLimits,
        read: impl FnOnce(ScopedReader<'_>) -> T,
    ) -> Result<T, DurableError> {
        Self::with_selected_reader(directory, pin, limits, None, read)
    }

    /// Apply the launcher's source and freshness selection before ranking or budgeting.
    pub fn with_selected_reader<'a, T>(
        directory: &Path,
        pin: impl Into<ReadPin<'a, &'a str>>,
        limits: ReadLimits,
        windows: Option<&super::SourceWindows>,
        read: impl FnOnce(ScopedReader<'_>) -> T,
    ) -> Result<T, DurableError> {
        let store = Self::at(directory)?;
        let pin = pin.into();
        let snapshot = store.snapshot_at_digest(pin.checkpoint_revision, pin.checkpoint_digest)?;
        let active = snapshot
            .catalog
            .active_revision(pin.scope)
            .map_err(DurableError::Generation)?;
        if active != Some(pin.generation) {
            return Err(DurableError::Generation(
                GenerationError::StaleActiveRevision,
            ));
        }
        let index = snapshot
            .catalog
            .index_selected(pin.scope, limits.max_postings, windows)
            .map_err(DurableError::Generation)?;
        Ok(read(ScopedReader {
            index,
            limits,
            windows,
        }))
    }

    /// Confirm the exact checkpoint from a previously uncertain commit.
    ///
    /// The writer lock covers verification and directory sync. If a later
    /// writer already replaced the checkpoint, reconcile the original
    /// operation through its scoped evidence and generation records.
    pub fn confirm_commit(
        &self,
        expected_revision: u64,
        expected_digest: &Digest,
    ) -> Result<Snapshot, DurableError> {
        let _lock = self.lock()?;
        let snapshot = self.snapshot_at(expected_revision, expected_digest)?;
        let directory = File::open(&self.directory)?;
        Self::sync_checkpoint_directory(&directory, snapshot.revision, expected_digest)?;
        Ok(snapshot)
    }

    pub fn record(
        &self,
        expected_checkpoint: u64,
        scope: Scope<'_>,
        payload: Vec<u8>,
        observation: Observation,
    ) -> Result<(u64, Digest), DurableError> {
        self.update(expected_checkpoint, |catalog| {
            catalog
                .record(scope, payload, observation)
                .map_err(DurableError::Catalog)
        })
    }

    /// Record a scoped batch in one checkpoint revision, returning digests in input order.
    pub fn record_batch(
        &self,
        expected_checkpoint: u64,
        scope: Scope<'_>,
        records: Vec<(Vec<u8>, Observation)>,
    ) -> Result<(u64, Vec<Digest>), DurableError> {
        Self::validate_batch(scope, &records)?;
        self.update(expected_checkpoint, |catalog| {
            Self::apply_batch(catalog, scope, records)
        })
    }

    /// Record observations and activate an exact manifest in the same checkpoint.
    pub fn record_and_refresh(
        &self,
        expected_checkpoint: u64,
        scope: Scope<'_>,
        expected_active: Option<u64>,
        records: Vec<(Vec<u8>, Observation)>,
        digests: &[&str],
    ) -> Result<(u64, u64), DurableError> {
        Self::validate_batch(scope, &records)?;
        self.update(expected_checkpoint, |catalog| {
            Self::apply_batch(catalog, scope, records)?;
            catalog
                .refresh_generation(scope, expected_active, digests)
                .map_err(DurableError::Generation)
        })
    }

    fn validate_batch(
        scope: Scope<'_>,
        records: &[(Vec<u8>, Observation)],
    ) -> Result<(), DurableError> {
        if !scope.is_valid() {
            return Err(DurableError::Catalog(CatalogError::InvalidScope));
        }
        let mut remaining = codec::MAX_BYTES as usize;
        for (payload, observation) in records {
            let bytes = codec::batch_record_bytes(payload, observation);
            remaining = remaining
                .checked_sub(bytes)
                .ok_or(DurableError::CheckpointLimit)?;
        }
        Ok(())
    }

    fn apply_batch(
        catalog: &mut Catalog,
        scope: Scope<'_>,
        records: Vec<(Vec<u8>, Observation)>,
    ) -> Result<Vec<Digest>, DurableError> {
        records
            .into_iter()
            .map(|(payload, observation)| {
                catalog
                    .record(scope, payload, observation)
                    .map_err(DurableError::Catalog)
            })
            .collect()
    }

    pub fn refresh_generation(
        &self,
        expected_checkpoint: u64,
        scope: Scope<'_>,
        expected_active: Option<u64>,
        digests: &[&str],
    ) -> Result<(u64, u64), DurableError> {
        self.update(expected_checkpoint, |catalog| {
            catalog
                .refresh_generation(scope, expected_active, digests)
                .map_err(DurableError::Generation)
        })
    }

    pub fn rollback_generation(
        &self,
        expected_checkpoint: u64,
        scope: Scope<'_>,
        expected_active: u64,
        restore_revision: u64,
    ) -> Result<(u64, u64), DurableError> {
        self.update(expected_checkpoint, |catalog| {
            catalog
                .rollback_generation(scope, expected_active, restore_revision)
                .map_err(DurableError::Generation)
        })
    }

    pub fn retire_generation(
        &self,
        expected_checkpoint: u64,
        scope: Scope<'_>,
        expected_active: u64,
        retired_revision: u64,
    ) -> Result<u64, DurableError> {
        self.update(expected_checkpoint, |catalog| {
            catalog
                .retire_generation(scope, expected_active, retired_revision)
                .map_err(DurableError::Generation)
        })
        .map(|(revision, ())| revision)
    }

    /// Storage-owner CAS for an independently approved erasure of one checkpoint.
    /// The caller pins eligibility, publication and hold authorities across this call.
    /// Existing promotion readers share this catalog lock. Their independent
    /// admission is never rewritten here.
    pub fn apply_source_erasure(
        &self,
        before: ReadPin<'_, &str>,
        after: &str,
        origins: &std::collections::BTreeSet<String>,
        advance_selected: bool,
        authorized: impl Fn() -> bool,
    ) -> Result<(), DurableError> {
        if origins.is_empty()
            || before.checkpoint_digest == after
            || !crate::ids::is_digest(before.checkpoint_digest)
            || !crate::ids::is_digest(after)
        {
            return Err(DurableError::InvalidCheckpoint);
        }
        let _lock = File::open(self.directory.join(LOCK))?;
        _lock.try_lock().map_err(io::Error::from)?;
        let image = self.snapshot()?;
        let next = before
            .checkpoint_revision
            .checked_add(1)
            .ok_or(DurableError::RevisionExhausted)?;
        let next_generation = before
            .generation
            .checked_add(1)
            .ok_or(DurableError::RevisionExhausted)?;
        if image.revision() == next
            && image.checkpoint_digest().as_str() == after
            && image
                .catalog()
                .active_revision(before.scope)
                .map_err(DurableError::Generation)?
                == Some(next_generation)
        {
            if image
                .catalog()
                .source_members(before.scope, origins)
                .map_err(DurableError::Catalog)?
                .values()
                .any(|r| !r.origins.is_empty())
            {
                return Err(DurableError::InvalidCheckpoint);
            }
            return Self::sync_checkpoint_directory(
                &File::open(&self.directory)?,
                next,
                image.checkpoint_digest(),
            );
        }
        if image.revision() != before.checkpoint_revision
            || image.checkpoint_digest().as_str() != before.checkpoint_digest
            || image
                .catalog()
                .active_revision(before.scope)
                .map_err(DurableError::Generation)?
                != Some(before.generation)
        {
            return Err(DurableError::CheckpointMismatch {
                revision: image.revision(),
            });
        }
        let (bytes, digest) = image
            .prepare_erasure_checkpoint(before.scope, origins, advance_selected)?
            .ok_or(DurableError::InvalidCheckpoint)?;
        if digest.as_str() != after {
            return Err(DurableError::CheckpointMismatch { revision: next });
        }
        self.publish_bytes(next, &bytes, &digest, authorized)
    }

    /// Expire unpinned records from one scope in a single checkpoint revision.
    pub fn expire_unpinned(
        &self,
        expected_checkpoint: u64,
        scope: Scope<'_>,
        cutoff_unix_secs: u64,
    ) -> Result<(u64, usize), DurableError> {
        self.update(expected_checkpoint, |catalog| {
            catalog
                .expire_unpinned(scope, cutoff_unix_secs)
                .map_err(DurableError::Catalog)
        })
    }

    fn at(directory: &Path) -> Result<Self, DurableError> {
        Ok(Self {
            directory: directory.canonicalize()?,
        })
    }

    fn lock(&self) -> Result<File, DurableError> {
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .open(self.directory.join(LOCK))?;
        lock.lock()?;
        Ok(lock)
    }

    fn update<T>(
        &self,
        expected_checkpoint: u64,
        apply: impl FnOnce(&mut Catalog) -> Result<T, DurableError>,
    ) -> Result<(u64, T), DurableError> {
        let _lock = self.lock()?;
        let mut snapshot = self.snapshot()?;
        if snapshot.revision != expected_checkpoint {
            return Err(DurableError::StaleRevision {
                current: snapshot.revision,
            });
        }
        let revision = snapshot
            .revision
            .checked_add(1)
            .ok_or(DurableError::RevisionExhausted)?;
        let result = apply(&mut snapshot.catalog)?;
        self.publish(revision, &snapshot.catalog)?;
        Ok((revision, result))
    }

    // Hold the lock before entering this method. A retry can discard a staging
    // file left by a writer that stopped before publication.
    fn publish(&self, revision: u64, catalog: &Catalog) -> Result<(), DurableError> {
        let (bytes, checkpoint_digest) = codec::encode(revision, catalog)?;
        self.publish_bytes(revision, &bytes, &checkpoint_digest, || true)
    }

    fn publish_bytes(
        &self,
        revision: u64,
        bytes: &[u8],
        checkpoint_digest: &Digest,
        authorized: impl Fn() -> bool,
    ) -> Result<(), DurableError> {
        let directory = File::open(&self.directory)?;
        let staging = self.directory.join(STAGING);
        match fs::remove_file(&staging) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&staging)?;
        file.write_all(bytes)?;
        file.sync_all()?;
        if !authorized() {
            fs::remove_file(staging)?;
            return Err(DurableError::InvalidCheckpoint);
        }
        fs::rename(staging, self.directory.join(CHECKPOINT))?;
        Self::sync_checkpoint_directory(&directory, revision, checkpoint_digest)
    }

    fn sync_checkpoint_directory(
        directory: &File,
        revision: u64,
        checkpoint_digest: &Digest,
    ) -> Result<(), DurableError> {
        directory
            .sync_all()
            .map_err(|source| DurableError::CommitUncertain {
                revision,
                checkpoint_digest: checkpoint_digest.clone(),
                source,
            })
    }
}

#[cfg(test)]
mod tests;
