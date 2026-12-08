//! Independently retained admission for one scoped catalog. Both directories
//! and their lock identities are controlled by the trusted storage operator.

use super::{DurableCatalog, DurableError, ReadPin, Scope, LOCK};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use writ_broker::workflow::{EvidenceCatalog, EvidenceFence, SourceUnavailable};

const CURRENT: &str = "promotion.pin";

/// The admission directory is independently retained across catalog restores.
pub struct PromotionCatalog {
    store: DurableCatalog,
    admission: PathBuf,
}

fn encode(pin: ReadPin<'_>) -> String {
    format!(
        "writ-promotion-pin/1\n{}\n{}\n{}\n{}\n{}\n",
        pin.scope.tenant,
        pin.scope.project,
        pin.checkpoint_revision,
        pin.checkpoint_digest.as_str(),
        pin.generation
    )
}

struct Fence {
    _admission: File,
    _catalog: File,
}

impl EvidenceFence for Fence {}

impl PromotionCatalog {
    /// Open existing, independently protected directories. This cannot authorize a pin.
    pub fn open(catalog: &Path, admission: &Path) -> Result<Self, DurableError> {
        let store = DurableCatalog::at(catalog)?;
        let admission = admission.canonicalize()?;
        if !admission.is_dir()
            || store.directory.starts_with(&admission)
            || admission.starts_with(&store.directory)
        {
            return Err(DurableError::InvalidCheckpoint);
        }
        Ok(Self { store, admission })
    }

    fn read_current(&self) -> io::Result<String> {
        let mut current = String::new();
        File::open(self.admission.join(CURRENT))?
            .take(1025)
            .read_to_string(&mut current)?;
        if current.len() > 1024 {
            return Err(io::ErrorKind::InvalidData.into());
        }
        Ok(current)
    }

    /// Operator-side compare-and-swap. The caller supplies independently authorized pins.
    /// A repeat of the same admission confirms its durability after an uncertain rename.
    pub fn admit(
        &self,
        previous: Option<ReadPin<'_>>,
        next: ReadPin<'_>,
    ) -> Result<(), DurableError> {
        let directory = File::open(&self.admission)?;
        directory.lock()?;
        let _lock = self.store.lock()?;
        let snapshot = self
            .store
            .snapshot_at(next.checkpoint_revision, next.checkpoint_digest)?;
        if snapshot
            .catalog()
            .active_revision(next.scope)
            .map_err(DurableError::Generation)?
            != Some(next.generation)
        {
            return Err(DurableError::InvalidCheckpoint);
        }
        File::open(&self.store.directory)?.sync_all()?;
        let replacement = encode(next);
        let current = match self.read_current() {
            Ok(value) => Some(value),
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(error) => return Err(error.into()),
        };
        if current.as_ref() == Some(&replacement) {
            directory.sync_all()?;
            return Ok(());
        }
        if current != previous.map(encode)
            || previous.is_some_and(|old| {
                old.scope != next.scope || old.checkpoint_revision >= next.checkpoint_revision
            })
        {
            return Err(DurableError::InvalidCheckpoint);
        }
        let staging = self.admission.join("promotion.staging");
        let mut file = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .mode(0o600)
            .open(&staging)?;
        file.write_all(replacement.as_bytes())?;
        file.sync_all()?;
        fs::rename(staging, self.admission.join(CURRENT))?;
        directory.sync_all()?;
        Ok(())
    }

    /// Hold the admitted generation and exact source observation through a consumer transaction.
    pub fn with_current_observation<T>(
        &self,
        scope: Scope<'_>,
        digest: &str,
        observation: &crate::Observation,
        consume: impl FnOnce() -> T,
    ) -> Result<T, SourceUnavailable> {
        let _fence = self.resolve_current(scope, &[digest], Some(observation))?;
        Ok(consume())
    }

    /// Hold the primary source observation and every cited evidence digest in
    /// one active generation through the consuming transaction.
    pub fn with_current_references<T>(
        &self,
        scope: Scope<'_>,
        primary: &str,
        observation: &crate::Observation,
        references: &[String],
        consume: impl FnOnce() -> T,
    ) -> Result<T, SourceUnavailable> {
        if references.len() > 32 {
            return Err(SourceUnavailable);
        }
        let digests: Vec<_> = std::iter::once(primary)
            .chain(references.iter().map(String::as_str))
            .collect();
        let _fence = self.resolve_current(scope, &digests, Some(observation))?;
        Ok(consume())
    }

    fn resolve_current(
        &self,
        scope: Scope<'_>,
        digests: &[&str],
        observation: Option<&crate::Observation>,
    ) -> Result<Fence, SourceUnavailable> {
        let directory = File::open(&self.admission).map_err(|_| SourceUnavailable)?;
        directory.try_lock_shared().map_err(|_| SourceUnavailable)?;
        let catalog = File::open(self.store.directory.join(LOCK)).map_err(|_| SourceUnavailable)?;
        catalog.try_lock_shared().map_err(|_| SourceUnavailable)?;
        let snapshot = self.store.snapshot().map_err(|_| SourceUnavailable)?;
        let active = snapshot
            .catalog()
            .active_revision(scope)
            .map_err(|_| SourceUnavailable)?
            .ok_or(SourceUnavailable)?;
        let pin = ReadPin {
            scope,
            generation: active,
            checkpoint_revision: snapshot.revision(),
            checkpoint_digest: snapshot.checkpoint_digest(),
        };
        if self.read_current().map_err(|_| SourceUnavailable)? != encode(pin) {
            return Err(SourceUnavailable);
        }
        let members = snapshot
            .catalog()
            .manifest(scope, active)
            .map_err(|_| SourceUnavailable)?;
        if digests.iter().any(|digest| {
            members
                .binary_search_by(|m| m.as_str().cmp(digest))
                .is_err()
        }) {
            return Err(SourceUnavailable);
        }
        let evidence = snapshot
            .catalog()
            .resolve_all(scope, digests)
            .map_err(|_| SourceUnavailable)?;
        if let Some(observation) = observation {
            if evidence
                .first()
                .is_none_or(|primary| !primary.observations().contains(observation))
            {
                return Err(SourceUnavailable);
            }
        }
        // Confirm any prior uncertain directory sync before the broker relies on the pin.
        directory.sync_all().map_err(|_| SourceUnavailable)?;
        Ok(Fence {
            _admission: directory,
            _catalog: catalog,
        })
    }
}

impl EvidenceCatalog for PromotionCatalog {
    fn resolve<'a>(
        &'a self,
        tenant: &str,
        project: &str,
        digests: &[&str],
    ) -> Result<Box<dyn EvidenceFence + 'a>, SourceUnavailable> {
        Ok(Box::new(self.resolve_current(
            Scope { tenant, project },
            digests,
            None,
        )?))
    }
}
